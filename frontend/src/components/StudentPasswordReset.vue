<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, errorMessage } from '../api/client'
import type { User } from '../api/types'

const props = defineProps<{ classId: string; student: User }>()
const emit = defineEmits<{ reset: [] }>()
const busy = ref(false)
const open = ref(false)
const result = ref<{ username: string; temporary_password: string; must_change_password: boolean } | null>(null)
let generation = 0
function clear() { open.value = false; result.value = null }
watch(() => [props.classId, props.student.id], () => { generation++; busy.value = false; clear() })
watch(open, value => { if (!value) result.value = null })
onBeforeUnmount(() => { generation++; clear() })
async function reset() {
  if (busy.value) return
  const token = generation; const classId = props.classId; const student = props.student
  busy.value = true
  try {
    await ElMessageBox.confirm(`确认重置 ${student.name || student.username}（${student.username}）的登录密码？旧密码和该学生的全部登录会话将立即失效。新临时密码仅显示一次，学生登录后必须修改。`, '重置学生密码', { type: 'warning', confirmButtonText: '确认重置密码', cancelButtonText: '取消' })
    if (token !== generation) return
    const response = await api<NonNullable<typeof result.value>>(`/classes/${classId}/students/${student.id}/reset-password`, { method: 'POST' })
    if (token !== generation) return
    result.value = response; open.value = true; emit('reset')
  } catch (failure) { if (token === generation && failure !== 'cancel' && failure !== 'close') ElMessage.error(errorMessage(failure)) }
  finally { if (token === generation) busy.value = false }
}
async function copy() {
  if (!result.value) return
  try { await navigator.clipboard.writeText(result.value.temporary_password); ElMessage.success('临时密码已复制，请单独告知该学生') }
  catch { ElMessage.warning('未能复制，请选中临时密码后手动复制。') }
}
</script>

<template>
  <el-button text :loading="busy" :aria-label="`重置 ${student.username} 的密码`" @click="reset">重置密码</el-button>
  <el-dialog v-model="open" title="临时密码 · 仅显示一次" width="500px" :close-on-click-modal="false" destroy-on-close @closed="clear">
    <template v-if="result"><p>账号：<strong>{{ result.username }}</strong></p><p>请将临时密码单独告知该学生，学生登录后必须设置新密码。</p><code class="temporary-password">{{ result.temporary_password }}</code><p class="muted">关闭后无法再次查看；如未保存，只能重新生成。旧密码和旧登录会话已失效。</p></template>
    <template #footer><el-button @click="copy">复制临时密码</el-button><el-button type="primary" @click="clear">已记录，关闭</el-button></template>
  </el-dialog>
</template>

<style scoped>
.temporary-password{display:block;padding:14px;background:var(--cc-selected,#f4f5f7);border:1px solid var(--cc-border,#e7e7e7);border-radius:6px;font-size:17px;overflow-wrap:anywhere;user-select:all}
</style>
