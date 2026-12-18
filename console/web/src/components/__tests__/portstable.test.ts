import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PortsTable from '@/components/run/PortsTable.vue'

const rows = [
  { name: 'chief', slot: 3, target: 'SAT_CHIEF', ports: { downlink: 5056, uplink: 5057, cfdp: 5303, truth: 5156 } },
]

describe('PortsTable', () => {
  it('lists each spacecraft with its target, slot and ground ports', () => {
    const cells = mount(PortsTable, { props: { rows, truth: true } })
      .findAll('tbody td')
      .map((td) => td.text())
    expect(cells).toEqual(['chief', 'SAT_CHIEF', '3', '5056', '5057', '5303', '5156'])
  })

  it('leaves out the truth port unless asked', () => {
    const wrapper = mount(PortsTable, { props: { rows } })
    expect(wrapper.text()).not.toContain('Truth')
    expect(wrapper.text()).not.toContain('5156')
  })
})
