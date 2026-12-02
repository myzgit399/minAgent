import { describe, expect, it } from 'vitest'

import { $lineWindow, lineWindowCss, normalizeLineWindow, setLineWindowFromConfig } from './line-window'

describe('line-window store', () => {
  it('defaults to 10', () => {
    expect($lineWindow.get()).toBe(10)
  })

  it.each([
    [0, 0],
    [2, 2],
    [10, 10],
    ['5', 5],
    [-3, 0],
    ['garbage', 10],
    [null, 10]
  ])('normalizeLineWindow(%p) = %p', (input, expected) => {
    expect(normalizeLineWindow(input)).toBe(expected)
  })

  it('setLineWindowFromConfig updates the atom', () => {
    setLineWindowFromConfig('7')
    expect($lineWindow.get()).toBe(7)
    setLineWindowFromConfig(0)
    expect($lineWindow.get()).toBe(0)
    setLineWindowFromConfig(10)
  })

  it('lineWindowCss scales with N rows and disables the clamp at 0', () => {
    expect(lineWindowCss(10)).toBe('calc(10 * var(--conversation-line-height))')
    expect(lineWindowCss(2, '1.2rem')).toBe('calc(2 * 1.2rem)')
    expect(lineWindowCss(0)).toBe('none')
  })
})
