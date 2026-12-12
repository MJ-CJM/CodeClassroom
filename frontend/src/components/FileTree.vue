<script setup lang="ts">
import { computed, ref } from 'vue';
import type { WorkspaceNode } from '../composables/workspaceTypes';
const props = defineProps<{ nodes: WorkspaceNode[]; selected: string | null; readonly: boolean }>();
const emit = defineEmits<{ select: [id: string]; create: [kind: 'file' | 'directory']; rename: []; move: []; remove: [] }>();
const collapsed = ref(new Set<string>());
const rows = computed(() => {
  const result: { node: WorkspaceNode; depth: number }[] = [];
  const visit = (parent: string | null, depth: number) => {
    if (depth > 12) return;
    const children = props.nodes.filter(n => n.parent_id === parent).sort((a, b) =>
      a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === 'directory' ? -1 : 1);
    for (const node of children) { result.push({ node, depth }); if (node.kind === 'directory' && !collapsed.value.has(node.id)) visit(node.id, depth + 1); }
  };
  visit(null, 0); return result;
});
function toggle(id: string) { const next = new Set(collapsed.value); if (next.has(id)) next.delete(id); else next.add(id); collapsed.value = next; }
</script>

<template>
  <section class="file-tree" aria-label="项目文件树">
    <div class="tree-title"><strong>项目文件</strong><button class="root-button" @click="emit('select', '')">选中根目录</button></div>
    <div v-if="!readonly" class="tree-tools">
      <el-button size="small" @click="emit('create', 'file')">+ 文件</el-button>
      <el-button size="small" @click="emit('create', 'directory')">+ 目录</el-button>
    </div>
    <div class="tree-nodes" role="tree">
      <div v-for="{ node, depth } in rows" :key="node.id" class="tree-row" :class="{ selected: node.id === selected }" :style="{ paddingLeft: `${8 + depth * 15}px` }" role="treeitem" :aria-selected="node.id === selected" :aria-level="depth + 1">
        <button v-if="node.kind === 'directory'" class="toggle" :aria-label="`${collapsed.has(node.id) ? '展开' : '折叠'} ${node.name}`" @click="toggle(node.id)">{{ collapsed.has(node.id) ? '▸' : '▾' }}</button>
        <span v-else class="file-icon">◇</span>
        <button class="node-name" :title="node.name" @click="emit('select', node.id)">{{ node.name }}<span v-if="node.kind === 'directory'" class="directory-slash">/</span></button>
      </div>
      <p v-if="!nodes.length" class="tree-empty">项目中还没有文件</p>
    </div>
    <div v-if="!readonly && selected" class="node-actions">
      <el-button size="small" @click="emit('rename')">重命名</el-button>
      <el-button size="small" @click="emit('move')">移动</el-button>
      <el-button size="small" type="danger" plain @click="emit('remove')">删除</el-button>
    </div>
  </section>
</template>

<style scoped>
.file-tree{height:100%;display:flex;flex-direction:column;background:#f9f9f9;border-right:1px solid #e7e7e7;min-width:0}.tree-title{display:flex;justify-content:space-between;gap:8px;padding:14px 12px;font-size:13px}.root-button,.toggle,.node-name{border:0;background:transparent;color:inherit;cursor:pointer}.root-button{font-size:11px;color:#727272;padding:0}.tree-tools{display:flex;gap:6px;padding:0 10px 12px}.tree-tools .el-button+.el-button,.node-actions .el-button+.el-button{margin:0}.tree-nodes{flex:1;overflow:auto;padding:4px 0}.tree-row{display:flex;align-items:center;height:31px;white-space:nowrap;color:#3f3f3f}.tree-row.selected{background:var(--cc-selected);color:var(--cc-primary)}.tree-row:hover{background:var(--cc-selected)}.toggle,.file-icon{width:18px;flex:none;font-size:13px;text-align:center}.node-name{font-family:inherit;font-size:13px;text-align:left;padding:4px 6px;overflow:hidden;text-overflow:ellipsis;flex:1}.directory-slash{color:#a1a1a1}.node-actions{display:flex;gap:4px;flex-wrap:wrap;padding:10px 8px;border-top:1px solid #e7e7e7}.tree-empty{font-size:12px;text-align:center;color:#a1a1a1}
</style>
