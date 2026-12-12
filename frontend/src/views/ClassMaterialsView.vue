<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { apiList, errorMessage } from '../api/client'
import type { Classroom } from '../api/types'
import ClassMaterials from '../components/ClassMaterials.vue'
import { session } from '../session'
let request = 0
const route = useRoute(); const classroom = ref<Classroom>(); const error = ref(''); const loading = ref(true)
async function load() {
  const token = ++request; const classId = route.params.id
  loading.value = true; error.value = ''
  try { const items = await apiList<Classroom>('/classes'); if (token !== request) return; classroom.value = items.find(item => item.id === classId); if (!classroom.value) error.value = '班级不存在或当前账号无权访问。' }
  catch (failure) { if (token === request) error.value = errorMessage(failure) } finally { if (token === request) loading.value = false }
}
watch(() => route.params.id, load, { immediate: true })
</script>
<template><div class="page-container"><div class="page-heading"><div><router-link :to="session.user?.role === 'teacher' ? '/teacher' : '/student'">← 返回工作台</router-link><h1 style="margin-top:18px">{{ classroom?.name || '我的课堂' }}</h1><p>把课堂提示和案例留在身边，按自己的节奏反复练习。</p></div></div><el-alert v-if="error" :title="error" type="error" :closable="false"><el-button link @click="load">重试</el-button></el-alert><el-skeleton v-else-if="loading" :rows="6" animated /><div v-else-if="classroom" class="panel" style="padding:24px"><el-alert v-if="classroom.archived_at" title="班级已归档，历史资料仍可查看和下载。" type="info" :closable="false" class="mb-16" /><ClassMaterials :key="classroom.id" :classroom="classroom" /></div></div></template>
