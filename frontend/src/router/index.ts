import { createRouter, createWebHistory } from 'vue-router'
import { loadSession, session } from '../session'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: () => session.user?.role === 'teacher' ? '/teacher' : '/student' },
    { path: '/login', component: () => import('../views/LoginView.vue'), meta: { title: '登录' } },
    { path: '/student', component: () => import('../views/StudentHome.vue'), meta: { role: 'student', title: '我的课堂' } },
    { path: '/teacher', component: () => import('../views/TeacherClasses.vue'), meta: { role: 'teacher', title: '班级管理' } },
    { path: '/classes/:id/materials', component: () => import('../views/ClassMaterialsView.vue'), meta: { title: '课堂资料' } },
    { path: '/teacher/assignments/:id', component: () => import('../views/TeacherAssignment.vue'), meta: { role: 'teacher', title: '作业与批改' } },
    { path: '/projects/:id', component: () => import('../views/WorkspaceView.vue'), meta: { title: '项目工作区' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})
router.beforeEach(async to => {
  try { await loadSession() } catch { if (to.path !== '/login') return { path: '/login', query: { next: to.fullPath, unavailable: '1' } } }
  if (!session.user && to.path !== '/login') return { path: '/login', query: { next: to.fullPath } }
  if (session.user && to.path === '/login' && !session.user.must_change_password) return session.user.role === 'teacher' ? '/teacher' : '/student'
  if (to.meta.role && session.user && to.meta.role !== session.user.role) return session.user.role === 'teacher' ? '/teacher' : '/student'
  document.title = `${String(to.meta.title || '编程课堂')} · CodeClassroom`
})
window.addEventListener('classroom:unauthorized', () => {
  if (router.currentRoute.value.path !== '/login') void router.push({ path: '/login', query: { next: router.currentRoute.value.fullPath, expired: '1' } })
})
export default router
