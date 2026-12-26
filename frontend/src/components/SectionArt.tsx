import type { ResearchPageInfo } from '@/routes/navigation'

// 入口图标只表示模块类别，不描绘标的价格、收益曲线或运行状态。
const illustrations = {
  '/market': (
    <>
      <path className="art-tint" d="m26 92 63-28 63 28-63 29z" />
      <path className="art-paper" d="m26 86 63-28 63 28-63 29z" />
      <path d="M26 86v6m63 23v6m63-35v6" />
      {[[54, 56, 22], [89, 31, 37], [124, 44, 28]].map(([x, y, h]) => (
        <g key={x} transform={`translate(${x} ${y})`}>
          <path d={`M0 -15V0M0 ${h}v14`} strokeWidth="2.6" />
          <path className="art-paper" d="m0-5 11 5L0 5l-11-5z" />
          <path className={x === 89 ? 'art-blue' : 'art-tint'} d={`M-11 0v${h}l11 5V5z`} />
          <path className={x === 89 ? 'art-ink' : 'art-blue'} d={`M11 0v${h}L0 ${h + 5}V5z`} />
        </g>
      ))}
    </>
  ),
  '/data': (
    <>
      <ellipse className="art-tint" cx="90" cy="99" rx="52" ry="18" />
      {[82, 58, 34].map((y) => (
        <g key={y} transform={`translate(90 ${y})`}>
          <path className="art-tint" d="M-44 0a44 14 0 0 0 88 0v14a44 14 0 0 1-88 0z" />
          <path className="art-blue" d="M16 13q28-3 28-13v14q0 10-28 13" stroke="none" />
          <ellipse className="art-paper" rx="44" ry="14" />
          <path d="m-33 15 7 2" strokeWidth="2.5" />
          <circle className="art-ink" cx="29" cy="16" r="1.7" />
        </g>
      ))}
      <ellipse className="art-soft" cx="90" cy="34" rx="30" ry="8" />
    </>
  ),
  '/strategies': (
    <>
      <path d="m44 79 46-24 46 24m-46-24v39" strokeDasharray="4 4" />
      {[[90, 15], [44, 57], [136, 57], [90, 80]].map(([x, y]) => (
        <g transform={`translate(${x} ${y})`} key={y + '-' + x}>
          <path className={y === 15 ? 'art-tint' : 'art-paper'} d="M0 0 21 10 0 21-21 10Z" />
          <path className={y === 15 ? 'art-blue' : 'art-tint'} d="m-21 10 21 11v20l-21-11z" />
          <path className={y === 15 ? 'art-ink' : 'art-blue'} d="M21 10 0 21v20l21-11z" />
        </g>
      ))}
    </>
  ),
  '/backtests': (
    <>
      <path className="art-tint" d="m46 38 67-23 11 5v73l-68 22-10-5z" />
      <path className="art-paper" d="m56 43 68-23v73l-68 22z" />
      <path d="m46 38 10 5m12 12 40-13M68 66l31-10M68 77l16-5M68 88l8-2" />
      <circle className="art-blue" cx="116" cy="84" r="30" />
      <circle className="art-paper" cx="121" cy="84" r="30" />
      <path d="M105 81a16 16 0 1 1 4 14M104 74l1 8 8-2m8-6v11l7 4" strokeWidth="2.5" />
    </>
  ),
}

export default function SectionArt({ path }: { path: ResearchPageInfo['path'] }) {
  return (
    <svg className="section-art" viewBox="0 0 180 132" fill="none" aria-hidden="true">
      <path className="art-guides" d="m0 88 152-72M8 119 173 41M36 132l144-68M5 46l169 80M4 14l175 83M80 6l98 46" />
      {illustrations[path]}
    </svg>
  )
}
