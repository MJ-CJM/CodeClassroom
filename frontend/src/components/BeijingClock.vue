<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'

const zone = 'Asia/Shanghai'
const date = new Intl.DateTimeFormat('sv-SE', {
  timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
})
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: zone, hourCycle: 'h23', hour: '2-digit', minute: '2-digit', second: '2-digit',
})
const now = ref(Date.now())
const day = computed(() => date.format(now.value))
const time = computed(() => clock.format(now.value))
let timer: ReturnType<typeof setTimeout> | undefined

function refresh() {
  clearTimeout(timer)
  if (document.hidden) return
  now.value = Date.now()
  timer = setTimeout(refresh, 1000 - now.value % 1000)
}
onMounted(() => {
  document.addEventListener('visibilitychange', refresh)
  refresh()
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', refresh)
  clearTimeout(timer)
})
</script>

<template>
  <div class="beijing-clock">
    <span>北京时间</span>
    <time :datetime="day + 'T' + time + '+08:00'"><span class="date">{{ day }}</span> {{ time }}</time>
  </div>
</template>

<style scoped>
.beijing-clock { display: flex; align-items: baseline; gap: 8px; white-space: nowrap; font-size: 12px; color: #707070 }
time { font-size: 14px; font-weight: 500; color: #373737; font-variant-numeric: tabular-nums }
.date { font-size: 12px; font-weight: 400; color: #606060; margin-right: 3px }
@media (max-width: 1100px) { .date { display: none } }
</style>
