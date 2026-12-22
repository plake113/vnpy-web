"""回测 CLI 策略选择与版本运行测试（issue #73）。

用临时 Parquet 日线、临时 SQLite 元数据与临时结果根目录验证：

- 完全省略策略选择与专属参数时仍运行默认 smoke-long 版本 1，摘要显示“链路验证”，
  与显式指定该版本发布的身份和执行结果一致；
- 只给标识、只给版本、只给参数、未知策略或未知版本均在读行情前失败、非零退出、
  不回退到其他版本且不发布结果目录；
- 解析身份、运行上下文与 manifest 使用同一策略标识与版本。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cli import backtest as cli
from tests.test_cli_backtest import (
    _run_args,
    install_settings,
    seed_database,
    write_market_fixture,
)


@pytest.fixture
def cli_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path]:
    market_root = tmp_path / "market"
    write_market_fixture(market_root)
    url = seed_database(tmp_path)
    install_settings(monkeypatch, database_url=url, market_root=market_root)
    return market_root, tmp_path


def _manifest(directory: Path) -> dict[str, object]:
    payload = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_parser_accepts_optional_strategy_selection_and_params(tmp_path: Path) -> None:
    default_args = cli.build_parser().parse_args(
        _run_args(tmp_path / "market", tmp_path / "results")
    )
    assert default_args.strategy_id is None
    assert default_args.strategy_version is None
    assert default_args.strategy_param is None

    explicit = cli.build_parser().parse_args(
        _run_args(
            tmp_path / "market",
            tmp_path / "results",
            strategy_id="smoke-long",
            strategy_version="1",
            strategy_param="fast_period=5",
        )
    )
    assert explicit.strategy_id == "smoke-long"
    assert explicit.strategy_version == "1"
    assert explicit.strategy_param == ["fast_period=5"]


def test_default_strategy_matches_explicit_smoke_long_and_shows_purpose(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    default_root = tmp_path / "results-default"
    explicit_root = tmp_path / "results-explicit"

    assert cli.main(_run_args(market_root, default_root)) == 0
    default_output = capsys.readouterr().out
    assert cli.main(
        _run_args(
            market_root,
            explicit_root,
            strategy_id="smoke-long",
            strategy_version="1",
        )
    ) == 0
    explicit_output = capsys.readouterr().out

    for output in (default_output, explicit_output):
        assert "策略：smoke-long（版本 1）" in output
        assert "策略用途：链路验证" in output

    default_directory = next(iter(default_root.iterdir()))
    explicit_directory = next(iter(explicit_root.iterdir()))
    default_manifest = _manifest(default_directory)
    explicit_manifest = _manifest(explicit_directory)
    assert default_manifest["strategy"] == {"id": "smoke-long", "version": "1", "parameters": {}}
    assert explicit_manifest["strategy"] == {"id": "smoke-long", "version": "1", "parameters": {}}
    # 除运行身份与创建时间外，两次发布内容完全相同。
    for manifest in (default_manifest, explicit_manifest):
        manifest.pop("run_id")
        manifest.pop("created_at")
    assert default_manifest == explicit_manifest
    for name in (
        "daily.jsonl",
        "positions.jsonl",
        "executions.jsonl",
        "trades.jsonl",
        "metrics.json",
    ):
        assert (default_directory / name).read_bytes() == (
            explicit_directory / name
        ).read_bytes()
    assert default_directory != explicit_directory


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"strategy_id": "smoke-long"}, "同时提供 --strategy-id 与 --strategy-version"),
        ({"strategy_version": "1"}, "同时提供 --strategy-id 与 --strategy-version"),
        ({"strategy_param": "fast_period=5"}, "提供了策略专属参数但未选择策略"),
        (
            {"strategy_id": "unknown", "strategy_version": "1"},
            "未知策略",
        ),
        (
            {"strategy_id": "smoke-long", "strategy_version": "9"},
            "未知策略版本",
        ),
        (
            {
                "strategy_id": "smoke-long",
                "strategy_version": "1",
                "strategy_param": "fast_period=5",
            },
            "未声明参数：fast_period",
        ),
        (
            {"strategy_id": "smoke-long", "strategy_version": "1", "strategy_param": "bad"},
            "NAME=VALUE",
        ),
        (
            {
                "strategy_id": "smoke-long",
                "strategy_version": "1",
                "strategy_param": "bad=1",
            },
            "未声明参数：bad",
        ),
    ],
)
def test_invalid_strategy_selection_fails_before_reading_market(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    message: str,
) -> None:
    market_root, tmp_path = cli_context
    output_root = tmp_path / "results"

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("策略选择错误不得读取配置、行情库或数据库")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "MarketStore", forbidden)
    monkeypatch.setattr(cli, "create_async_engine", forbidden)

    exit_code = cli.main(_run_args(market_root, output_root, **overrides))

    assert exit_code == 1
    assert message in capsys.readouterr().err
    assert not output_root.exists() or list(output_root.iterdir()) == []


def test_unknown_version_does_not_publish_or_fallback(
    cli_context: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    market_root, tmp_path = cli_context
    output_root = tmp_path / "results"

    exit_code = cli.main(
        _run_args(
            market_root,
            output_root,
            strategy_id="smoke-long",
            strategy_version="2",
        )
    )

    assert exit_code == 1
    error = capsys.readouterr().err
    assert "未知策略版本" in error
    assert "已登记版本：1" in error
    assert not output_root.exists() or list(output_root.iterdir()) == []


class _ParameterizedPolicy:
    strategy_id = "param-smoke"
    strategy_version = "1"

    def __init__(self, parameters: dict[str, object]) -> None:
        self.parameters = parameters

    def __call__(self, _observation: object) -> object:
        from app.domain.strategy import Action

        return Action()


def test_parameterized_strategy_publishes_and_shows_effective_parameters(
    cli_context: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from decimal import Decimal

    from app.domain.enums import Interval
    from app.domain.strategy_catalog import builtin_strategy_registry
    from app.domain.strategy_registry import (
        StrategyBuildContext,
        StrategyDescriptor,
        StrategyParameterSpec,
        StrategyParameterType,
    )

    market_root, tmp_path = cli_context
    descriptor = StrategyDescriptor(
        strategy_id="param-smoke",
        version="1",
        purpose="带参数链路验证",
        interval=Interval.DAILY,
        minimum_lookback_bars=1,
        parameters=(
            StrategyParameterSpec(
                name="window",
                value_type=StrategyParameterType.INTEGER,
                required=True,
                description="观察窗口",
                minimum=1,
            ),
            StrategyParameterSpec(
                name="ratio",
                value_type=StrategyParameterType.DECIMAL,
                required=False,
                description="比例",
                minimum=Decimal("0"),
            ),
        ),
    )

    def factory(context: StrategyBuildContext) -> object:
        return _ParameterizedPolicy(dict(context.parameters))

    def registry() -> object:
        instance = builtin_strategy_registry()
        instance.register(descriptor, factory=factory)  # type: ignore[arg-type]
        return instance

    monkeypatch.setattr(cli, "builtin_strategy_registry", registry)
    output_root = tmp_path / "results"

    first_args = _run_args(
        market_root,
        output_root,
        strategy_id="param-smoke",
        strategy_version="1",
    ) + ["--strategy-param", "window=20", "--strategy-param", "ratio=0.0150"]
    assert cli.main(first_args) == 0
    first_output = capsys.readouterr().out
    assert "策略：param-smoke（版本 1）" in first_output
    assert "策略参数：ratio=0.015，window=20" in first_output

    second_args = _run_args(
        market_root,
        output_root,
        strategy_id="param-smoke",
        strategy_version="1",
    ) + ["--strategy-param", "window=60", "--strategy-param", "ratio=0.0300"]
    assert cli.main(second_args) == 0
    second_output = capsys.readouterr().out
    assert "策略参数：ratio=0.03，window=60" in second_output

    directories = list(output_root.iterdir())
    assert len(directories) == 2
    manifests = [_manifest(directory) for directory in directories]
    assert len({manifest["run_id"] for manifest in manifests}) == 2
    assert {manifest["schema_version"] for manifest in manifests} == {3}
    snapshots = {
        manifest["market_data"]["snapshot_id"] for manifest in manifests  # type: ignore[index]
    }
    assert len(snapshots) == 1
    strategies = {
        json.dumps(manifest["strategy"], sort_keys=True, ensure_ascii=False)
        for manifest in manifests
    }
    assert strategies == {
        json.dumps(
            {
                "id": "param-smoke",
                "version": "1",
                "parameters": {"ratio": "0.015", "window": 20},
            },
            sort_keys=True,
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "id": "param-smoke",
                "version": "1",
                "parameters": {"ratio": "0.03", "window": 60},
            },
            sort_keys=True,
            ensure_ascii=False,
        ),
    }
    by_parameters = {
        tuple(sorted(_manifest(directory)["strategy"]["parameters"].items())): directory  # type: ignore[index, union-attr]
        for directory in directories
    }
    for parameters, expected in (
        ((("ratio", "0.015"), ("window", 20)), "ratio=0.015，window=20"),
        ((("ratio", "0.03"), ("window", 60)), "ratio=0.03，window=60"),
    ):
        directory = by_parameters[parameters]
        assert cli.main(["show", str(directory)]) == 0
        assert f"策略参数：{expected}" in capsys.readouterr().out
