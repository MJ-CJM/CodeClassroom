import type { ProjectTemplate } from '../api/types'

export function changes(before: ProjectTemplate, after: ProjectTemplate) {
  const old = new Map(before.nodes.map(node => [node.path, node]))
  const result: string[] = []
  for (const node of after.nodes) {
    const prior = old.get(node.path)
    if (!prior) result.push('新增 ' + node.path)
    else if (prior.kind !== node.kind || prior.content !== node.content) result.push('修改 ' + node.path)
    old.delete(node.path)
  }
  for (const path of old.keys()) result.push('移除 ' + path)
  return result
}
