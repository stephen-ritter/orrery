import { createRouter, createWebHistory } from 'vue-router'
import { session, type Role } from '@/auth/session'

/** Where a user lands: the library for authors, the runs for observers, their own runs otherwise. */
export function home(): string {
  if (session.can('author')) return '/scenarios'
  return session.can('observer') ? '/runs' : '/mine'
}

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: () => home() },
    {
      path: '/scenarios',
      name: 'scenarios',
      component: () => import('./views/ScenariosView.vue'),
      meta: { title: 'Scenarios', role: 'author' },
    },
    {
      path: '/scenarios/:library/:stem',
      name: 'editor',
      component: () => import('./views/EditorView.vue'),
      props: true,
      meta: { title: 'Editor', role: 'author' },
    },
    {
      path: '/models',
      name: 'models',
      component: () => import('./views/ModelsView.vue'),
      meta: { title: 'Models', role: 'author' },
    },
    {
      path: '/packs',
      name: 'packs',
      component: () => import('./views/PacksView.vue'),
      meta: { title: 'Mission packs', role: 'author' },
    },
    {
      path: '/runs',
      name: 'runs',
      component: () => import('./views/RunsView.vue'),
      meta: { title: 'Runs', role: 'observer' },
    },
    {
      path: '/runs/:id',
      name: 'run',
      component: () => import('./views/RunView.vue'),
      props: true,
      meta: { title: 'Run', role: 'observer' },
    },
    {
      path: '/runs/:id/visualize',
      name: 'run-visualize',
      component: () => import('./views/VisualizeView.vue'),
      props: true,
      meta: { title: 'Visualize', role: 'observer' },
    },
    {
      path: '/runs/:id/plan',
      name: 'run-plan',
      component: () => import('./views/PlanView.vue'),
      props: true,
      meta: { title: 'Plan', role: 'observer' },
    },
    {
      path: '/drafts/:id',
      name: 'draft-plan',
      component: () => import('./views/PlanView.vue'),
      props: (to) => ({ id: String(to.params.id), beforeLaunch: true }),
      meta: { title: 'Plan before launch', role: 'observer' },
    },
    {
      path: '/flights/:name/visualize',
      name: 'flight-visualize',
      component: () => import('./views/VisualizeView.vue'),
      props: true,
      meta: { title: 'Visualize', role: 'observer' },
    },
    {
      path: '/mine',
      name: 'mine',
      component: () => import('./views/MyRunsView.vue'),
      meta: { title: 'My runs' },
    },
    {
      path: '/mine/:id',
      name: 'my-run',
      component: () => import('./views/MyRunView.vue'),
      props: true,
      meta: { title: 'My run' },
    },
    { path: '/runs/:id/3d', redirect: (to) => `/runs/${to.params.id}/visualize` },
    { path: '/flights/:name/3d', redirect: (to) => `/flights/${to.params.name}/visualize` },
    {
      path: '/flights/:name/debrief',
      redirect: (to) => ({ path: `/flights/${to.params.name}/visualize`, query: { debrief: '1' } }),
    },
    {
      path: '/flights/:name',
      name: 'flight',
      component: () => import('./views/FlightView.vue'),
      props: true,
      meta: { title: 'Flight record', role: 'observer' },
    },
    {
      path: '/ports',
      name: 'ports',
      component: () => import('./views/PortsView.vue'),
      meta: { title: 'Ground ports', role: 'observer' },
    },
    {
      path: '/system',
      name: 'system',
      component: () => import('./views/SystemView.vue'),
      meta: { title: 'System', role: 'observer' },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = title ? `${title} · orrery console` : 'orrery console'
})

// Views the signed-in user's roles cannot use open their home view; the API refuses them regardless.
router.beforeEach((to) => {
  const role = to.meta.role as Role | undefined
  if (role && !session.can(role)) return home()
})
