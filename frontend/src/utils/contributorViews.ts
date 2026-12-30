export const contributorViews = [
  { id: 'quadrant', path: '/contributor-board', name: '贡献分布' },
  { id: 'ranking', path: '/contributor-board/ranking', name: '贡献排行' },
  { id: 'reports', path: '/contributor-board/reports', name: '综合报告' },
  { id: 'sync', path: '/contributor-board/sync', name: '数据同步' },
  { id: 'settings', path: '/contributor-board/settings', name: '分析设置' },
] as const

export type ContributorView = (typeof contributorViews)[number]
