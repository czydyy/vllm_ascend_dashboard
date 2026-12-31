import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  WEIGHT_DIMENSIONS,
  compareScoringVersions,
  formatWeightPercent,
  isLegacyFractionalWeights,
  normalizeWeights,
  toCanonicalManualWeights,
  toWeightPercentValue,
} from './contributorBoard'

const { get, post } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('./api', () => ({
  default: { get, post },
}))

const CANONICAL_DEFAULT_WEIGHTS = {
  commit_count: 25,
  code_files: 15,
  doc_files: 10,
  pr_merged_rate: 15,
  pr_total: 10,
  active_days_90: 15,
  span_days: 10,
}

const LEGACY_FRACTIONAL_WEIGHTS = {
  commit_count: 0.25,
  code_files: 0.15,
  doc_files: 0.1,
  pr_merged_rate: 0.15,
  pr_total: 0.1,
  active_days_90: 0.15,
  span_days: 0.1,
}

function sumValues(record: Record<string, number>): number {
  return Math.round(Object.values(record).reduce((sum, value) => sum + value, 0) * 100) / 100
}

beforeEach(() => {
  get.mockReset()
  post.mockReset()
})

describe('Contributor Board 权重归一化与展示换算', () => {
  it('7 维权重配置统一使用 0–100 标准量纲', () => {
    expect(WEIGHT_DIMENSIONS).toHaveLength(7)
    for (const dim of WEIGHT_DIMENSIONS) {
      expect(dim.min).toBe(0)
      expect(dim.max).toBe(100)
      expect(dim.step).toBe(1)
    }
  })

  it('normalizeWeights 保持标准 0–100 权重并精确归一化至合计 100', () => {
    expect(normalizeWeights(CANONICAL_DEFAULT_WEIGHTS)).toEqual(CANONICAL_DEFAULT_WEIGHTS)
    expect(sumValues(normalizeWeights(CANONICAL_DEFAULT_WEIGHTS))).toBe(100)

    // 手动调节后合计非 100（如 110）也精确归一化至 100.00
    const adjusted = normalizeWeights({ ...CANONICAL_DEFAULT_WEIGHTS, commit_count: 35 })
    expect(sumValues(adjusted)).toBe(100)
    expect(adjusted.commit_count).toBeGreaterThan(31)
    expect(adjusted.commit_count).toBeLessThan(32)

    // 7 个等权输入（100/7 无限循环小数）也必须精确合计 100
    const equalSeven = normalizeWeights({
      commit_count: 10,
      code_files: 10,
      doc_files: 10,
      pr_merged_rate: 10,
      pr_total: 10,
      active_days_90: 10,
      span_days: 10,
    })
    expect(sumValues(equalSeven)).toBe(100)
    expect(Object.values(equalSeven).every(v => v === 14.29 || v === 14.28)).toBe(true)

    // 历史 0–1 比例权重归一化后同样落到 0–100 标准量纲
    expect(normalizeWeights(LEGACY_FRACTIONAL_WEIGHTS)).toEqual(CANONICAL_DEFAULT_WEIGHTS)
  })

  it('normalizeWeights 正确处理全 0、零值维度、非法值与空对象', () => {
    expect(normalizeWeights({})).toEqual({})

    const allZero = normalizeWeights({
      commit_count: 0,
      code_files: 0,
      doc_files: 0,
      pr_merged_rate: 0,
      pr_total: 0,
      active_days_90: 0,
      span_days: 0,
    })
    expect(sumValues(allZero)).toBe(100)

    // 单个维度置 0 时不会分到余数
    const withZero = normalizeWeights({ a: 1, b: 1, c: 1, zero: 0 })
    expect(withZero.zero).toBe(0)
    expect(sumValues(withZero)).toBe(100)

    // 负数与 NaN 归零
    const withInvalid = normalizeWeights({ a: 20, b: -5, c: Number.NaN, d: 30 })
    expect(withInvalid).toEqual({ a: 40, b: 0, c: 0, d: 60 })
  })

  it('formatWeightPercent 同时兼容标准 0–100 与历史 0–1 归档版本，杜绝 2500.0% 与 0.3%', () => {
    expect(isLegacyFractionalWeights(CANONICAL_DEFAULT_WEIGHTS)).toBe(false)
    expect(isLegacyFractionalWeights(LEGACY_FRACTIONAL_WEIGHTS)).toBe(true)
    expect(isLegacyFractionalWeights([0.35, 0.35, 0.35])).toBe(true) // 1.05 边界
    expect(isLegacyFractionalWeights([0.5, 0.6])).toBe(false) // 1.1 > 1.05

    // 标准 0–100 权重：绝不乘 100 变成 2500.0%
    expect(formatWeightPercent(25, CANONICAL_DEFAULT_WEIGHTS)).toBe('25.0%')
    expect(formatWeightPercent(15, CANONICAL_DEFAULT_WEIGHTS)).toBe('15.0%')
    // 标准 0–100 中极小维度（如 0.5%）有上下文时不被误判为 0–1 比例
    expect(formatWeightPercent(0.5, { commit_count: 99.5, doc_files: 0.5 })).toBe('0.5%')
    expect(formatWeightPercent(0, CANONICAL_DEFAULT_WEIGHTS)).toBe('0.0%')

    // 历史 0–1 归档版本：自动 ×100 显示为 25.0%，绝不显示 0.3%
    expect(formatWeightPercent(0.25, LEGACY_FRACTIONAL_WEIGHTS)).toBe('25.0%')
    expect(formatWeightPercent(0.15, LEGACY_FRACTIONAL_WEIGHTS)).toBe('15.0%')
    expect(formatWeightPercent(0, LEGACY_FRACTIONAL_WEIGHTS)).toBe('0.0%')

    // 数组形式上下文（用于 weight_diff 批量换算）
    expect(toWeightPercentValue(0.25, Object.values(LEGACY_FRACTIONAL_WEIGHTS))).toBeCloseTo(25, 5)
    expect(toWeightPercentValue(25, Object.values(CANONICAL_DEFAULT_WEIGHTS))).toBe(25)

    // 省略上下文时的兜底行为
    expect(formatWeightPercent(25)).toBe('25.0%')
    expect(formatWeightPercent(0.25)).toBe('25.0%')
  })

  it('toCanonicalManualWeights 整理 7 维编辑草稿并自动放大历史 0–1 权重', () => {
    expect(toCanonicalManualWeights(CANONICAL_DEFAULT_WEIGHTS)).toEqual(CANONICAL_DEFAULT_WEIGHTS)
    expect(toCanonicalManualWeights(LEGACY_FRACTIONAL_WEIGHTS)).toEqual(CANONICAL_DEFAULT_WEIGHTS)
  })
})

describe('Contributor Board 权重版本对比接口契约', () => {
  it('compareScoringVersions 使用 POST 方法与查询参数 version_id_a / version_id_b 且不传请求体', async () => {
    const mockResult = {
      version_a: { id: 1, version: 'v1.0.0', weights: CANONICAL_DEFAULT_WEIGHTS },
      version_b: { id: 2, version: 'v1.1.0', weights: { ...CANONICAL_DEFAULT_WEIGHTS, commit_count: 30, doc_files: 5 } },
      weight_diff: {
        commit_count: { from: 25, to: 30, change: 5, change_pct: 20 },
      },
      score_impact: {
        contributor_count: 10,
        quadrant_changes: [{ login: 'example-dev', from: 'ENCOURAGE', to: 'INCENTIVE', old_score: 38, new_score: 42 }],
      },
    }
    post.mockResolvedValueOnce({ data: mockResult })

    const data = await compareScoringVersions(1, 2)

    expect(get).not.toHaveBeenCalled()
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith(
      '/contributor-board/settings/scoring/versions/compare',
      null,
      { params: { version_id_a: 1, version_id_b: 2 } },
    )
    expect(data).toEqual(mockResult)
  })
})
