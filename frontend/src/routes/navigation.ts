// 侧栏、工作台入口和路由共用一份清单，顺序按研究活动排列。
export const sections = [
  {
    label: '市场',
    pages: [
      {
        path: '/market',
        name: '行情',
        summary: '日线与 1 分钟 K 线',
      },
      {
        path: '/data',
        name: '数据',
        summary: '历史覆盖、来源与质量检查',
      },
    ],
  },
  {
    label: '研究',
    pages: [
      {
        path: '/strategies',
        name: '策略',
        summary: '策略目录、版本与参数方案',
      },
      {
        path: '/backtests',
        name: '回测',
        summary: '历史报告、任务记录与本机草稿',
      },
    ],
  },
] as const

export type ResearchPageInfo = (typeof sections)[number]['pages'][number]

export const backtestRoutes = {
  report: '/backtests/reports/:runId',
  compare: '/backtests/compare',
} as const
