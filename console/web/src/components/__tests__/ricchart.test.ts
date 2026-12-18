import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import type { Relative } from '@/globe/relative'

// ECharts draws to a canvas jsdom lacks; the stand-in maps 1 m to 1 px about (150, 150).
const fake = {
  setOption: vi.fn(),
  resize: vi.fn(),
  on: vi.fn(),
  dispose: vi.fn(),
  dispatchAction: vi.fn(),
  getOption: () => ({ dataZoom: [] }),
  convertFromPixel: (_: unknown, [x, y]: number[]) => [x - 150, 150 - y],
  convertToPixel: (_: unknown, [x, y]: number[]) => [150 + x, 150 - y],
}
vi.mock('echarts/core', () => ({ use: vi.fn(), init: vi.fn(() => fake) }))
vi.mock('echarts/charts', () => ({ LinesChart: {}, ScatterChart: {} }))
vi.mock('echarts/components', () => ({ GridComponent: {}, DataZoomComponent: {} }))
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }))

const { default: RicChart } = await import('@/components/globe/RicChart.vue')
const { default: RicPlot } = await import('@/components/globe/RicPlot.vue')

const series: Relative[] = [
  {
    index: 1,
    name: 'deputy',
    color: '#ffb454',
    ric: [-5, 100, 2],
    range: 100.1,
    rate: 0,
    path: [
      { t: 0, ric: [-5, 100, 2] },
      { t: 60, ric: [-5, 100, 2] },
    ],
  },
  {
    index: 2,
    name: 'trailer',
    color: '#7ee787',
    ric: [10, -120, -40],
    range: 127,
    rate: 0.1,
    path: [
      { t: 0, ric: [8, -100, -30] },
      { t: 60, ric: [10, -120, -40] },
    ],
  },
]

/** Move the cursor to pixel `(x, y)` and let the once-per-frame search run. */
async function moveTo(w: ReturnType<typeof mount>, x: number, y: number): Promise<void> {
  await w.find('.host').trigger('mousemove', { clientX: x, clientY: y })
  await nextTick()
}

describe('RicChart', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe(): void {}
        disconnect(): void {}
      },
    )
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      cb(0)
      return 0
    })
  })
  afterEach(() => vi.unstubAllGlobals())

  it('shows the values of the point under the cursor', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief' } })
    // trailer now: in-track -120, radial 10 -> pixel (30, 140)
    await moveTo(w, 32, 141)
    const tip = w.find('.tip')
    expect(tip.exists(), 'a tooltip near the trailer').toBe(true)
    expect(tip.text()).toContain('trailer')
    expect(tip.text()).toContain('relative to chief')
    expect(tip.text()).toContain('-120.0 m')
    expect(tip.text()).toContain('-40.0 m')
  })

  it('reads the newest sample when a spacecraft holds station', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ic', reference: 'chief' } })
    // deputy: in-track 100, cross-track 2 -> pixel (250, 148)
    await moveTo(w, 250, 148)
    expect(w.find('.tip').text()).toContain('T+1:00')
  })

  it('shows no tooltip away from every point and clears it on leave', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief' } })
    await moveTo(w, 150, 20)
    expect(w.find('.tip').exists(), 'no tooltip far from the points').toBe(false)
    await moveTo(w, 250, 155)
    expect(w.find('.tip').exists()).toBe(true)
    await w.find('.host').trigger('mouseleave')
    expect(w.find('.tip').exists(), 'tooltip after mouseleave').toBe(false)
  })

  it('emits expand from the full-screen button', async () => {
    const w = mount(RicChart, { props: { series, plane: 'ir', reference: 'chief', compact: true, expandable: true } })
    await w.find('button.expand').trigger('click')
    expect(w.emitted('expand')).toHaveLength(1)
  })
})

describe('RicPlot', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe(): void {}
        disconnect(): void {}
      },
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  it('draws the I–R, I–C and R–C planes and opens the one asked for', async () => {
    const w = mount(RicPlot, { props: { rows: series, reference: 'chief', hidden: [] } })
    expect(w.findAll('figcaption').map((c) => c.text())).toEqual(['I–R', 'I–C', 'R–C'])
    await w.findAll('button.expand')[2].trigger('click')
    expect(w.emitted('expand')?.[0], 'the plane opened').toEqual(['rc'])
  })

  it('collapses to its header and asks to expand again', async () => {
    const w = mount(RicPlot, { props: { rows: series, reference: 'chief', hidden: [], collapsed: true } })
    expect(w.find('.planes').exists(), 'charts while collapsed').toBe(false)
    expect(w.text()).toContain('relative to chief')
    const toggle = w.find('header button')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    await toggle.trigger('click')
    expect(w.emitted('update:collapsed')?.[0]).toEqual([false])
  })
})
