<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import BeijingClock from './components/BeijingClock.vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, errorMessage } from './api/client'
import type { User } from './api/types'
import { session, logout, changePassword } from './session'
import { MIN_PASSWORD_LENGTH, PASSWORD_LENGTH_MESSAGE, validNewPassword } from './passwordPolicy'
import { clearUserDrafts } from './composables/draftCache'

const router = useRouter()
const route = useRoute()
const offline = ref(!navigator.onLine)
const updateNetwork = () => { offline.value = !navigator.onLine }
window.addEventListener('online', updateNetwork)
window.addEventListener('offline', updateNetwork)
onBeforeUnmount(() => { window.removeEventListener('online', updateNetwork); window.removeEventListener('offline', updateNetwork) })
const home = computed(() => session.user?.role === 'teacher' ? '/teacher' : '/student')
const passwordOpen = ref(false)
const profileOpen = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const profileName = ref('')
const saving = ref(false)
const formError = ref('')
const forced = computed(() => !!session.user?.must_change_password)
watch(forced, value => { if (value) passwordOpen.value = true }, { immediate: true })
watch(passwordOpen, () => { formError.value = ''; currentPassword.value = ''; newPassword.value = ''; confirmPassword.value = '' })
async function submitPassword() {
  formError.value = ''
  if (!validNewPassword(newPassword.value)) { formError.value = PASSWORD_LENGTH_MESSAGE; return }
  if (newPassword.value !== confirmPassword.value) { formError.value = '两次输入的新密码不一致。'; return }
  saving.value = true
  try {
    await changePassword(currentPassword.value, newPassword.value)
    passwordOpen.value = false
    ElMessage.success('密码已修改，请使用新密码重新登录。本机未同步草稿仍保留。')
    await router.push({ path: '/login', query: { next: route.fullPath } })
  } catch (error) { formError.value = errorMessage(error) } finally { saving.value = false }
}
async function submitProfile() {
  if (!profileName.value.trim()) { formError.value = '请输入姓名。'; return }
  saving.value = true; formError.value = ''
  try { session.user = await api<User>('/auth/me', { method: 'PATCH', body: { name: profileName.value.trim() } }); profileOpen.value = false; ElMessage.success('个人信息已更新') }
  catch (error) { formError.value = errorMessage(error) } finally { saving.value = false }
}
async function signOut() {
  try { await ElMessageBox.confirm('退出将清除这个账号在本机保存的草稿副本。请确认工作区已显示“已保存”，未同步内容清除后无法恢复。', '退出当前账号', { confirmButtonText: '确认退出并清除本机草稿', cancelButtonText: '返回检查', type: 'warning' }) } catch { return }
  const userId = session.user?.id
  try {
    await logout()
    // Stop and flush the workspace before clearing so its route guard cannot recreate a draft.
    const detail = { waitUntil: [] as Promise<void>[] }
    window.dispatchEvent(new CustomEvent('classroom:explicit-logout', { detail }))
    await Promise.all(detail.waitUntil)
    if (userId) {
      await clearUserDrafts(userId)
      for (const key of Object.keys(sessionStorage)) if (key.startsWith(`classroom-material-draft:${userId}:`)) sessionStorage.removeItem(key)
    }
    await router.push('/login')
  } catch (error) { ElMessage.error(errorMessage(error)) }
}
function command(value: string) {
  if (value === 'logout') void signOut()
  if (value === 'password') passwordOpen.value = true
  if (value === 'profile') { profileName.value = session.user?.name || ''; formError.value = ''; profileOpen.value = true }
}
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <router-link :to="session.user ? home : '/login'" class="brand" aria-label="CodeClassroom 首页"><span class="brand-mark">C<span>_</span></span><span>CodeClassroom<small>编程课堂</small></span></router-link>
      <nav v-if="session.user && !forced" class="header-nav" aria-label="主导航"><router-link :to="home">{{ session.user.role === 'teacher' ? '班级与作业' : '我的课堂' }}</router-link><span class="header-context">{{ route.meta.title }}</span></nav>
      <div class="header-end">
        <BeijingClock />
        <el-dropdown v-if="session.user" @command="command" trigger="click">
          <button class="account-button"><span class="avatar">{{ (session.user.name || session.user.username).slice(0, 1) }}</span><span>{{ session.user.name || session.user.username }}<small>{{ session.user.role === 'teacher' ? '教师' : '学生' }}</small></span><span aria-hidden="true">⌄</span></button>
          <template #dropdown><el-dropdown-menu><el-dropdown-item command="profile">个人信息</el-dropdown-item><el-dropdown-item command="password">修改密码</el-dropdown-item><el-dropdown-item command="logout" divided>退出登录</el-dropdown-item></el-dropdown-menu></template>
        </el-dropdown>
      </div>
    </header>
    <div v-if="offline" class="offline-banner" role="status">网络已断开。工作区编辑保留在本机，重新连接后再同步；运行和提交需要联网。</div>
    <main class="app-main"><router-view v-if="!forced" /><div v-else class="page-container"><el-alert title="首次登录请先修改初始密码" type="info" :closable="false" description="修改完成后使用新密码登录，即可进入课堂。" /></div></main>
    <el-dialog v-model="passwordOpen" :title="forced ? '设置你的新密码' : '修改密码'" width="440px" :close-on-click-modal="!forced" :close-on-press-escape="!forced" :show-close="!forced">
      <p class="muted" v-if="forced">初始密码仅用于首次登录。请设置至少 {{ MIN_PASSWORD_LENGTH }} 位的新密码。</p>
      <el-alert v-if="formError" :title="formError" type="error" :closable="false" class="mb-16" />
      <el-form label-position="top" @submit.prevent="submitPassword"><el-form-item label="当前密码"><el-input v-model="currentPassword" type="password" show-password autocomplete="current-password" /></el-form-item><el-form-item label="新密码"><el-input v-model="newPassword" type="password" show-password autocomplete="new-password" /></el-form-item><el-form-item label="再次输入新密码"><el-input v-model="confirmPassword" type="password" show-password autocomplete="new-password" @keyup.enter="submitPassword" /></el-form-item></el-form>
      <template #footer><el-button v-if="!forced" @click="passwordOpen = false">取消</el-button><el-button v-else @click="signOut">退出登录</el-button><el-button type="primary" :loading="saving" @click="submitPassword">修改并重新登录</el-button></template>
    </el-dialog>
    <el-dialog v-model="profileOpen" title="个人信息" width="420px"><el-alert v-if="formError" :title="formError" type="error" :closable="false" class="mb-16" /><el-form label-position="top"><el-form-item label="学号 / 账号"><el-input :model-value="session.user?.username" disabled /></el-form-item><el-form-item label="姓名 / 英文名"><el-input v-model="profileName" maxlength="100" /></el-form-item><p v-if="session.user?.role === 'student'" class="muted">英文名需 2–80 个字符，以英文字母开头，其余可用英文字母、数字、.、_、-，不含空格；唯一时可用于登录，重名请使用学号。修改姓名会改变英文名登录入口，学号、密码和作业保持不变。</p></el-form><template #footer><el-button @click="profileOpen = false">取消</el-button><el-button type="primary" :loading="saving" @click="submitProfile">保存</el-button></template></el-dialog>
  </div>
</template>
