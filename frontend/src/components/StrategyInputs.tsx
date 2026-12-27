import type { Strategy } from '@/types/workflow'
import type { Issues } from '@/utils/configuration'

export function StrategyInputs({ strategy, values, update, errors }: {
  strategy: Strategy; values: Record<string, string>; update: (value: Record<string, string>) => void; errors: Issues
}) {
  if (!strategy.parameters.length) return errors.strategy_parameters
    ? <p role="alert">{errors.strategy_parameters}</p> : <p>该版本没有专属参数。</p>
  const dual = strategy.strategy_id === 'dual-ma-long' && strategy.strategy_version === '1'
  return (
    <>
      <div className="research-fields">
        {strategy.parameters.map(p => {
          const error = errors['strategy_parameters.' + p.name]
          return <label key={p.name}>{p.description}{p.required && ' *'}
            <input value={values[p.name] ?? ''} maxLength={256} aria-invalid={!!error}
              inputMode={p.value_type === 'integer' ? 'numeric' : 'decimal'}
              onChange={e => update({ ...values, [p.name]: e.target.value })} />
            <small>{p.name} · {p.value_type === 'integer' ? '整数' : '十进制'}
              {p.minimum != null && ' ≥ ' + p.minimum}{p.maximum != null && ' ≤ ' + p.maximum}</small>
            {error && <small className="field-error">{error}</small>}
          </label>
        })}
      </div>
      {strategy.constraints.map(rule => <p key={rule.code} className="bt-muted">{rule.description}</p>)}
      {errors.strategy_parameters && <p role="alert">{errors.strategy_parameters}</p>}
      {dual && <div className="bt-actions">
        {[['5', '20'], ['10', '30']].map(([fast, slow]) =>
          <button key={fast} type="button" className="bt-link"
            onClick={() => update({ fast_period: fast, slow_period: slow })}>载入示例 {fast}/{slow}</button>)}
      </div>}
    </>
  )
}
