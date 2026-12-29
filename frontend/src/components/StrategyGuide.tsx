import type { Strategy } from '@/types/workflow'

// 仅对应 domain/dual_ma_strategy.py 与 smoke_strategy.py 已核对的版本。
export default function StrategyGuide({ strategy }: { strategy: Strategy }) {
  const dual = strategy.strategy_id === 'dual-ma-long'
  if (strategy.strategy_version !== '1' || (!dual && strategy.strategy_id !== 'smoke-long')) {
    return <p className="bt-notice">此版本尚无已核对的规则说明，请以目录声明为准。</p>
  }
  return <>
    <figure className="signal-guide">
      <figcaption>{dual ? '双均线多头 · 上穿' : '仅用于链路验证 · 开仓'}流程示意，非实际运行记录</figcaption>
      <ol>
        <li><small>前置条件</small><strong>{dual ? '空仓，前一根快线 ≤ 慢线' : '空仓且有可见日线'}</strong></li>
        <li><small>当根收盘决策</small><strong>{dual ? '快线 > 慢线，核对止损' : '核对初始止损'}</strong></li>
        <li><small>最早下一根执行</small><strong>环境核对开仓条件并定仓</strong></li>
      </ol>
    </figure>
    <dl className="rule-notes">
      <dt>入场</dt>
      <dd>{dual ? '按已收盘日线计算简单移动平均。至少观察慢线周期加一根，空仓上穿时才申请开多。持仓不加仓、不主动调整止损。'
        : '无专属参数。空仓时只要有可见行情且初始止损有效，即申请开多。此策略仅用于链路验证。'}</dd>
      <dt>初始止损</dt>
      <dd>在可见窗口内，取低点严格低于收盘价且最接近收盘价的已确认底分形，减去 0.25 倍 ATR14。无合格分形时用收盘价减去 2 倍 ATR14。
        向下对齐最小价格变动。止损须为正且低于收盘价，无法确定时放弃本次信号。</dd>
      <dt>退出</dt>
      <dd>{dual ? '前一根快线 ≥ 慢线、当根快线 < 慢线构成下穿。持仓时申请全部平仓，空仓时不卖空。当根相等不触发交叉。'
        : '入场当根等待，跨过至少一个交易会话后申请全量平仓。'}</dd>
      <dt>执行边界</dt>
      <dd>收盘申请不保证成交。保护性止损可在日内触发，最后一根不强制平仓。</dd>
    </dl>
  </>
}
