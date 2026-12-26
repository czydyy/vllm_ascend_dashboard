import dayjs from 'dayjs'
import type { Member, Permission, Role } from '../../services/iam'

export const canDelegate = (item: Permission) => item.level === 'O' || item.level === 'D'

// Only add dependencies, never optional sibling operations. Removing a prerequisite
// clears downstream actions so a hidden selection cannot become active later.
export function changeSelection(
  catalog: Permission[], selected: string[], code: string, checked: boolean,
): string[] {
  const allowed = new Map(catalog.filter(canDelegate).map((item) => [item.code, item]))
  const chosen = new Set(selected.filter((item) => allowed.has(item)))
  function add(key: string) {
    const item = allowed.get(key)
    if (!item || chosen.has(key)) return
    chosen.add(key)
    item.requires.forEach(add)
  }
  if (checked) add(code)
  else chosen.delete(code)

  let size
  do {
    size = chosen.size
    for (const key of chosen) {
      if (allowed.get(key)?.requires.some((req) => !chosen.has(req))) chosen.delete(key)
    }
  } while (chosen.size !== size)
  return [...chosen].sort()
}

export function permissionSources(member: Member, roles: Role[]) {
  const sources = new Map<string, string[]>()
  const effective = new Set(member.permissions)
  for (const role of roles) {
    if (!member.roles.includes(role.code)) continue
    for (const code of role.permissions) {
      if (effective.has(code)) sources.set(code, [...(sources.get(code) ?? []), role.name])
    }
  }
  return sources
}

// Only explicitly selected assignments go back to the server. A departed or
// expired role may still have a historical entry in role_expirations.
export function selectedExpirations(codes: string[], expirations: Member['role_expirations']) {
  return Object.fromEntries(codes.map((code) => [code, expirations?.[code] ?? null]))
}

export function expiredRoles(member: Member) {
  return Object.entries(member.role_expirations ?? {})
    .filter(([code, end]) => end && !member.roles.includes(code))
    .map(([code]) => code)
}

export function expiryLabel(end: string | null | undefined) {
  return end ? dayjs(end).format('YYYY-MM-DD HH:mm:ss') : '永久'
}
