export interface WorkflowBranchOption {
  label: string
  value: string
}

export function normalizeSelectedBranches(values: readonly string[]): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const raw of values) {
    const trimmed = raw.trim()
    if (!trimmed) continue
    const lowered = trimmed.toLowerCase()
    if (lowered === 'all') return []
    if (seen.has(lowered)) continue
    seen.add(lowered)
    result.push(trimmed)
  }
  return result
}

export function parseUrlBranches(raw: string | null): string[] {
  if (!raw) return []
  return normalizeSelectedBranches(raw.split(','))
}

export function serializeUrlBranches(branches: readonly string[]): string | null {
  const normalized = normalizeSelectedBranches(branches)
  return normalized.length > 0 ? normalized.join(',') : null
}

export function buildBranchFilterOptions(
  availableBranches: readonly string[] | undefined,
  selectedBranches: readonly string[],
): WorkflowBranchOption[] {
  const seen = new Set<string>()
  const options: WorkflowBranchOption[] = []

  const append = (items: readonly string[] | undefined) => {
    if (!items) return
    for (const item of items) {
      const trimmed = item.trim()
      if (!trimmed) continue
      const lowered = trimmed.toLowerCase()
      if (seen.has(lowered)) continue
      seen.add(lowered)
      options.push({ label: trimmed, value: trimmed })
    }
  }

  append(availableBranches)
  append(selectedBranches)
  return options
}
