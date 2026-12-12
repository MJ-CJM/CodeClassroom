<script setup lang="ts">
import { ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { login } from '../session'
import { errorMessage } from '../api/client'

const router = useRouter()
const route = useRoute()
const username = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')
async function submit() {
  if (!username.value.trim() || !password.value) { error.value = '请输入账号和密码。'; return }
  error.value = ''; loading.value = true
  try {
    const user = await login(username.value.trim(), password.value)
    password.value = ''
    const next = typeof route.query.next === 'string' ? route.query.next : ''
    await router.push(next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/login') ? next : user.role === 'teacher' ? '/teacher' : '/student')
  } catch (failure) { error.value = errorMessage(failure) } finally { loading.value = false }
}
</script>
<template>
  <div class="login-layout">
    <section class="login-story"><span class="eyebrow">CODE · LEARN · GROW</span><h1>每一次尝试，<br />都离理解更近。</h1><p>把想法写成代码，在一次次运行与反馈中，<br />建立自己的编程思路。</p><div class="code-preview" aria-hidden="true"><div class="code-dots"><i></i><i></i><i></i><span>Main.java</span></div><pre><span class="code-purple">public class</span> Main {
    <span class="code-purple">public static void</span> main(String[] args) {
        System.out.println(<span class="code-yellow">"Hello, classroom!"</span>);
    }
}</pre><div class="code-output"><span>›</span> Hello, classroom!</div></div><div class="login-note"><span class="note-dot"></span>从一个小问题开始，写下你的解法。</div></section>
    <section class="login-card"><span class="eyebrow">欢迎回来</span><h2>进入你的课堂</h2><p class="muted">学生可使用学号、账号或符合规则且唯一的英文名登录；教师使用账号。</p><el-alert v-if="route.query.expired" title="登录已过期，请重新登录。本机未同步草稿仍保留。" type="warning" :closable="false" class="mb-16" /><el-alert v-if="route.query.unavailable" title="暂时无法连接服务器，请稍后重试。" type="warning" :closable="false" class="mb-16" /><el-alert v-if="error" :title="error" type="error" :closable="false" class="mb-16" />
      <el-form label-position="top" size="large" @submit.prevent="submit"><el-form-item label="学号 / 账号 / 英文名"><el-input v-model="username" placeholder="输入学号、账号或英文名" autocomplete="username" aria-label="账号" :disabled="loading" /></el-form-item><el-form-item label="密码"><el-input v-model="password" type="password" show-password placeholder="输入密码" autocomplete="current-password" aria-label="密码" :disabled="loading" /></el-form-item><el-button type="primary" native-type="submit" class="full-width" :loading="loading">登录课堂 <span class="button-arrow">→</span></el-button></el-form><p class="login-help">英文名不区分大小写，重名时请使用学号；登录方式不改变原密码和作业。</p><p class="login-help">首次登录需要修改初始密码。学生忘记密码请联系任课教师，教师账号请联系学校运维人员重置。</p>
    </section>
  </div>
</template>
