// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { resetTranslator, setTranslator } from '../i18n/t'
import { ModelPicker } from './ModelPicker'

import type { PickerProvider } from './ModelPicker'

const PROVIDERS: PickerProvider[] = [
  { id: 'anthropic', name: 'Anthropic', models: ['claude-opus-4-5', 'claude-sonnet-4-5'], labels: { 'claude-opus-4-5': { label: 'Opus', context_window: 200000 } } },
  { id: 'openrouter', name: 'OpenRouter', models: ['openai/gpt-4o'] },
]

function draw(over: Partial<Parameters<typeof ModelPicker>[0]> = {}) {
  const picks: Array<[string, string, boolean]> = []
  const closes: number[] = []
  render(
    <ModelPicker
      title="Chat"
      providers={PROVIDERS}
      current={{ model: 'openai/gpt-4o', provider: 'openrouter' }}
      onPick={(m, p, typed) => picks.push([m, p, typed])}
      onClose={() => closes.push(1)}
      emptyNote="none"
      {...over}
    />,
  )
  return { picks, closes }
}

const measured = Object.getOwnPropertyDescriptor(HTMLDivElement.prototype, 'getBoundingClientRect')

afterEach(() => {
  cleanup()
  resetTranslator()
  document.body.innerHTML = ''
  if (measured) Object.defineProperty(HTMLDivElement.prototype, 'getBoundingClientRect', measured)
})

describe('model picker', () => {
  const grouped: PickerProvider[] = [
    { id: 'agent', name: 'Qwen', section: 'Agent models', models: ['shared'], labels: { shared: { label: 'Native model' } }, mark: <span>Q</span> },
    { id: 'raven-a', name: 'Provider A', section: 'Raven models', detail: 'Provider A', models: ['shared'], labels: { shared: { label: 'Configured model' } } },
    { id: 'raven-b', name: 'Provider B', section: 'Raven models', detail: 'Provider B', models: ['shared'], labels: { shared: { label: 'Configured model' } } },
  ]

  it('groups native and Raven choices and keeps identical model ids distinct', () => {
    const { picks } = draw({ grouped: true, providers: grouped, current: { model: 'shared', provider: 'raven-b' } })
    expect(screen.getByRole('region', { name: 'Agent models' })).toBeTruthy()
    const raven = screen.getByRole('region', { name: 'Raven models' })
    const rows = raven.querySelectorAll('button')
    expect(rows).toHaveLength(2)
    expect(rows[0]!.getAttribute('aria-pressed')).toBe('false')
    expect(rows[1]!.getAttribute('aria-pressed')).toBe('true')
    fireEvent.click(rows[0]!)
    fireEvent.click(rows[1]!)
    fireEvent.click(screen.getByText('Native model'))
    expect(picks).toEqual([['shared', 'raven-a', false], ['shared', 'raven-b', false], ['shared', 'agent', false]])
  })

  it('searches names and providers across groups and never submits an unlisted model', () => {
    const { picks } = draw({ grouped: true, providers: grouped, allowTyped: false })
    const field = screen.getByRole('textbox')
    fireEvent.change(field, { target: { value: 'provider b' } })
    expect(document.querySelectorAll('.model-picker-option')).toHaveLength(1)
    fireEvent.keyDown(field, { key: 'Enter' })
    fireEvent.change(field, { target: { value: 'native model' } })
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true })
    expect(picks).toHaveLength(1)
    fireEvent.keyDown(field, { key: 'Enter' })
    fireEvent.change(field, { target: { value: 'unknown' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(picks).toEqual([['shared', 'raven-b', false], ['shared', 'agent', false]])
  })

  it('navigates grouped choices with arrows while preserving search editing and footer actions', () => {
    const anchor = document.createElement('span')
    const trigger = document.createElement('button')
    anchor.appendChild(trigger)
    document.body.appendChild(anchor)
    const { picks, closes } = draw({ grouped: true, providers: grouped, anchor: trigger, footer: <button>Use agent settings</button> })
    const field = screen.getByRole('textbox')
    const rows = document.querySelectorAll('.model-picker-option')
    fireEvent.keyDown(field, { key: 'Home' })
    expect(document.activeElement).toBe(field)
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(rows[0])
    fireEvent.keyDown(rows[0]!, { key: 'End' })
    expect(document.activeElement).toBe(rows[2])
    fireEvent.keyDown(rows[2]!, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(rows[1])
    fireEvent.keyDown(rows[1]!, { key: 'Escape' })
    expect(closes).toEqual([1])
    expect(document.activeElement).toBe(trigger)
    fireEvent.change(field, { target: { value: 'unknown' } })
    expect(document.querySelectorAll('.model-picker-section')).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'Use agent settings' })).toBeTruthy()
    expect(picks).toEqual([])
  })

  it('marks every provider row with its own mark, not just its name', () => {
    /* The icons were dropped on the grounds that the table lived across a
       forbidden import edge. It does not: `ProviderMark` is in this same
       layer, and the gate only forbids `components -> features`. The composer's
       picker and onboarding both show them, so the settings picker was the
       only surface without. */
    draw()
    const rows = document.querySelectorAll('.model-picker-prov')
    expect(rows.length).toBe(2)
    for (const row of rows) {
      expect(row.querySelector('img, svg, [class*=mark], [class*=ico]'), row.textContent || '').toBeTruthy()
    }
  })

  /* A heading stays on one line and gives way at its end rather than wrapping
     (page.css, `.model-picker-name`, pinned by
     scripts/gates/model-picker-css.test.mjs): so the name is its own element for
     that rule to reach, and the row carries the whole name for the case where it
     does give way. */
  it('names each provider in an element of its own, with the whole name on the row', () => {
    draw({ providers: [{ id: 'minimax_oauth', name: 'MiniMax Global (OAuth)', models: ['MiniMax-M3'] }] })
    const row = document.querySelector<HTMLElement>('.model-picker-prov')!
    expect(row.querySelector('.model-picker-name')!.textContent).toBe('MiniMax Global (OAuth)')
    expect(row.title).toBe('MiniMax Global (OAuth)')
  })

  it('opens on the current provider, shows its models with names and windows, and marks the current one', () => {
    setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
    draw()
    expect(screen.getByText('OpenRouter').closest('button')!.getAttribute('aria-current')).toBe('true')
    expect(screen.getByText('openai/gpt-4o').closest('button')!.getAttribute('aria-pressed')).toBe('true')
    fireEvent.click(screen.getByText('Anthropic'))
    expect(screen.getByText('Opus')).toBeTruthy()
    expect(screen.getByText('200k')).toBeTruthy()
  })

  it('picks a listed model as not typed, and a typed id as typed against the shown provider', () => {
    setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
    const { picks } = draw()
    fireEvent.click(screen.getByText('openai/gpt-4o'))
    const box = screen.getByPlaceholderText('gui.model.pick_search')
    fireEvent.change(box, { target: { value: 'sonnet' } })
    /* The filter moves to the provider that has a hit. */
    expect(screen.getByText('claude-sonnet-4-5')).toBeTruthy()
    fireEvent.change(box, { target: { value: 'brand-new-model' } })
    fireEvent.click(screen.getByText('gui.model.pick_use {"id":"brand-new-model"}'))
    expect(picks).toEqual([['openai/gpt-4o', 'openrouter', false], ['brand-new-model', 'anthropic', true]])
  })

  /* The document owns Escape too: its escape table closes the drawer the
     picker hangs in, so a picker that let its Escape through took the drawer
     with it. From the search field and from a row the reader moved to alike. */
  it('closes on Escape and does not let it reach the document', () => {
    const { closes } = draw()
    let reached = 0
    const sentinel = (): void => {
      reached += 1
    }
    document.addEventListener('keydown', sentinel)
    try {
      fireEvent.keyDown(document.querySelector('.model-picker-search input')!, { key: 'Escape' })
      fireEvent.keyDown(document.querySelector('.model-picker-prov')!, { key: 'Escape' })
      expect(closes.length).toBe(2)
      expect(reached).toBe(0)
      /* Only Escape is kept: any other key still reaches the document. */
      fireEvent.keyDown(document.querySelector('.model-picker-search input')!, { key: 'a' })
      expect(reached).toBe(1)
    } finally {
      document.removeEventListener('keydown', sentinel)
    }
  })

  /* The field takes focus once the picker is placed, and without a scroll: an
     autoFocus fired while the picker was still in the flow, the drawer's scroller
     jumped to show it, and the row the picker was then placed under had moved. */
  it('takes focus after it is placed, without scrolling anything to reach it', () => {
    const seen: Array<{ preventScroll?: boolean; placed: string }> = []
    const focus = HTMLInputElement.prototype.focus
    HTMLInputElement.prototype.focus = function (this: HTMLInputElement, opts?: FocusOptions) {
      seen.push({ preventScroll: opts?.preventScroll, placed: this.closest<HTMLElement>('.model-picker')?.style.position ?? '' })
      return focus.call(this, opts)
    }
    try {
      const anchor = document.createElement('div')
      document.body.appendChild(anchor)
      draw({ anchor })
      expect(seen).toEqual([{ preventScroll: true, placed: 'fixed' }])
      expect(document.activeElement).toBe(document.querySelector('.model-picker-search input'))
    } finally {
      HTMLInputElement.prototype.focus = focus
    }
  })

  it('Enter takes the first match, Escape closes, and an exact typed id is not offered twice', () => {
    setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
    const { picks, closes } = draw()
    const box = screen.getByPlaceholderText('gui.model.pick_search')
    fireEvent.change(box, { target: { value: 'openai/gpt-4o' } })
    expect(screen.queryByText('gui.model.pick_use {"id":"openai/gpt-4o"}')).toBeNull()
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(picks).toEqual([['openai/gpt-4o', 'openrouter', false]])
    fireEvent.keyDown(box, { key: 'Escape' })
    expect(closes).toEqual([1])
  })

  it('offers listed ids only when the caller cannot take a typed one', () => {
    setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
    const { picks } = draw({ allowTyped: false })
    const box = screen.getByPlaceholderText('gui.model.pick_search')
    fireEvent.change(box, { target: { value: 'brand-new-model' } })
    expect(screen.queryByText('gui.model.pick_use {"id":"brand-new-model"}')).toBeNull()
    expect(screen.getByText('gui.model.pick_none')).toBeTruthy()
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(picks).toEqual([])
    fireEvent.change(box, { target: { value: 'sonnet' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(picks).toEqual([['claude-sonnet-4-5', 'anthropic', false]])
  })

  it('says why the list is empty when no provider can serve the role', () => {
    draw({ providers: [], current: null })
    expect(screen.getByText('none')).toBeTruthy()
  })
})

/* An anchor whose rect the placement can read, inside a dialog with a rect of
   its own. happy-dom measures everything as zero, so the geometry under test
   has to be the geometry this states. */
function anchored(rowTop: number): HTMLButtonElement {
  const dialog = document.createElement('div')
  dialog.className = 'smodal'
  dialog.getBoundingClientRect = () => ({ top: 100, bottom: 780, left: 200, right: 1200, width: 1000, height: 680, x: 200, y: 100, toJSON: () => ({}) }) as DOMRect
  const row = document.createElement('button')
  row.getBoundingClientRect = () => ({ top: rowTop, bottom: rowTop + 30, left: 700, right: 900, width: 200, height: 30, x: 700, y: rowTop, toJSON: () => ({}) }) as DOMRect
  dialog.appendChild(row)
  document.body.appendChild(dialog)
  return row
}

/* A window for the placement to measure against. happy-dom reports zero for
   both, and the panel goes down or up by how much room the WINDOW has below the
   row -- not the dialog, which only decides how far right it may reach. */
function windowed(w = 1280, h = 900): void {
  Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: w })
  Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: h })
}

/* The panel's own size, which `anchorRow` reads back after parking it at 0,0.
   400 tall is what the settings stylesheet gives it. */
function sized(): void {
  Object.defineProperty(HTMLDivElement.prototype, 'getBoundingClientRect', {
    configurable: true,
    writable: true,
    value(this: HTMLDivElement) {
      if (!this.classList.contains('model-picker')) return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
      const top = parseFloat(this.style.top || '0')
      const left = parseFloat(this.style.left || '0')
      return { top, bottom: top + 400, left, right: left + 560, width: 560, height: 400, x: left, y: top, toJSON: () => ({}) } as DOMRect
    },
  })
}

describe('the picker floats against the row that opened it', () => {
  it('matches a grouped picker to its trigger width', () => {
    sized()
    windowed()
    const anchor = anchored(200)
    const rect = anchor.getBoundingClientRect()
    anchor.getBoundingClientRect = () => ({ ...rect, width: 360, right: rect.left + 360 }) as DOMRect
    draw({ anchor, grouped: true, fitContent: true })
    expect((screen.getByRole('dialog') as HTMLElement).style.width).toBe('360px')
  })

  it('keeps grouped search and footer readable at a narrow trigger, within the viewport', () => {
    sized()
    windowed()
    draw({ anchor: anchored(200), grouped: true, fitContent: true })
    const pop = screen.getByRole('dialog') as HTMLElement
    expect(pop.style.width).toBe('240px')
    windowed(240)
    fireEvent(window, new Event('resize'))
    expect(pop.style.width).toBe('208px')
    expect(parseFloat(pop.style.left) + parseFloat(pop.style.width)).toBeLessThanOrEqual(228)
  })

  it('shrinks grouped search results without changing the selected provider', () => {
    sized()
    const measure = HTMLDivElement.prototype.getBoundingClientRect
    HTMLDivElement.prototype.getBoundingClientRect = function () {
      const rect = measure.call(this)
      if (!this.classList.contains('model-picker')) return rect
      const height = this.querySelectorAll('.model-picker-option').length > 1 ? 300 : 150
      return { ...rect, height, bottom: rect.top + height } as DOMRect
    }
    windowed()
    draw({ anchor: anchored(200), grouped: true, fitContent: true })
    const pop = screen.getByRole('dialog') as HTMLElement
    expect(pop.style.height).toBe('300px')
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'gpt-4o' } })
    expect(pop.style.height).toBe('150px')
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '' } })
    expect(pop.style.height).toBe('300px')
  })

  it('uses the measured content height for a short list', () => {
    sized()
    const measure = HTMLDivElement.prototype.getBoundingClientRect
    HTMLDivElement.prototype.getBoundingClientRect = function () {
      const rect = measure.call(this)
      return this.classList.contains('model-picker') ? { ...rect, height: 150, bottom: rect.top + 150 } as DOMRect : rect
    }
    windowed()
    draw({ anchor: anchored(200), fitContent: true })
    expect((screen.getByRole('dialog') as HTMLElement).style.height).toBe('150px')
  })
  it('hangs below a row with room under it', () => {
    sized()
    windowed()
    const row = anchored(200)
    draw({ anchor: row })
    const pop = screen.getByRole('dialog') as HTMLDivElement
    expect(pop.style.position).toBe('fixed')
    /* 230 is the row's bottom, plus the 6px gap. */
    expect(pop.style.top).toBe('236px')
  })

  /* The entrance is live on the frame `anchorRow` settles the panel, and its
     first keyframe draws the panel above where it will sit. A rect read through
     that transform adds its shift to the inline top, which outlives the
     animation -- the panel then settles low (or high) for the rest of its life.
     `shift` is that frame's displacement, in the direction the keyframe draws. */
  function animating(shift: number): void {
    Object.defineProperty(HTMLDivElement.prototype, 'getBoundingClientRect', {
      configurable: true,
      writable: true,
      value(this: HTMLDivElement) {
        if (!this.classList.contains('model-picker')) return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
        const top = parseFloat(this.style.top || '0')
        const left = parseFloat(this.style.left || '0')
        /* Taken out of the reading only when the sample suppresses the
           animation, which is what `parkedAt` marks with an important
           transform. */
        const drawn = this.style.getPropertyPriority('transform') === 'important' ? 0 : shift
        const at = top + drawn
        return { top: at, bottom: at + 400, left, right: left + 560, width: 560, height: 400, x: left, y: at, toJSON: () => ({}) } as DOMRect
      },
    })
  }

  it('settles below the row without the entrance transform it is wearing', () => {
    animating(-8)
    windowed()
    const row = anchored(200)
    draw({ anchor: row })
    const pop = screen.getByRole('dialog') as HTMLDivElement
    /* The 8px the first keyframe draws above the settled box is not a
       correction for the panel's own placement. */
    expect(pop.style.top).toBe('236px')
    expect(pop.style.getPropertyValue('transform'), 'the sample leaves the panel its animation').toBe('')
  })

  it('settles above the row without the entrance transform it is wearing', () => {
    animating(8)
    windowed()
    /* The same row as the flip test: the shelf below is too short, so the
       panel opens upward. */
    const row = anchored(700)
    draw({ anchor: row })
    const pop = screen.getByRole('dialog') as HTMLDivElement
    expect(pop.style.top).toBe('294px')
  })

  it('flips above a row the panel would overrun', () => {
    sized()
    windowed()
    /* Bottom at 730, so the shelf below it in a 900px window is 156 -- under the
       65% of the panel's height that is worth reading, and the ceiling above is
       roomier. That is the only case that goes up. */
    const row = anchored(700)
    draw({ anchor: row })
    const pop = screen.getByRole('dialog') as HTMLDivElement
    /* The row's top less the panel and the gap. */
    expect(pop.style.top).toBe('294px')
  })

  it('closes once the row it names has scrolled away, and not before', () => {
    sized()
    windowed()
    let top = 200
    const row = anchored(top)
    row.getBoundingClientRect = () => ({ top, bottom: top + 30, left: 700, right: 900, width: 200, height: 30, x: 700, y: top, toJSON: () => ({}) }) as DOMRect
    const { closes } = draw({ anchor: row })
    document.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(closes, 'a scroll that did not move the row is not a reason to close').toEqual([])
    top = 120
    document.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(closes).toEqual([1])
  })

  it('stays open when the scroll comes from inside the panel, though the row shifts with it', () => {
    sized()
    windowed()
    let top = 200
    const row = anchored(top)
    row.getBoundingClientRect = () => ({ top, bottom: top + 30, left: 700, right: 900, width: 200, height: 30, x: 700, y: top, toJSON: () => ({}) }) as DOMRect
    const { closes } = draw({ anchor: row })
    /* The panel's own model list is a scroller, and the listener is on the
       document in capture phase, so sliding it reaches the listener -- and the
       enclosing dialog re-centring under the panel moves the row's top. The
       shift alone cannot tell that scroll from the row leaving; the target can. */
    top = 160
    fireEvent.scroll(document.querySelector('.model-picker-right')!)
    expect(closes, 'the panel\'s own list scrolled, not the list under it').toEqual([])
    /* A scroll the panel did not originate still closes it. */
    top = 120
    document.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(closes).toEqual([1])
  })

  it('re-places rather than closes when a resize slides the row sideways', () => {
    sized()
    windowed()
    /* The dialog is min(1000px, 94vw), so a narrower window moves the row
       horizontally with its top unchanged. Closing on that would take the panel
       away for a gesture that did not touch the list. */
    let left = 700
    const row = anchored(200)
    row.getBoundingClientRect = () => ({ top: 200, bottom: 230, left, right: left + 200, width: 200, height: 30, x: left, y: 200, toJSON: () => ({}) }) as DOMRect
    const { closes } = draw({ anchor: row })
    const pop = screen.getByRole('dialog') as HTMLDivElement
    /* Left-aligned to the row, with the WIDTH giving way instead: from the row's
       700 to 20px inside the dialog's 1200 is 480, so nothing crosses the card's
       edge and the panel still starts where the field does. */
    expect(pop.style.left).toBe('700px')
    expect(pop.style.width).toBe('480px')
    left = 420
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(closes, 'a resize moves the dialog around the row, it does not take the row away').toEqual([])
    expect(pop.style.left).toBe('420px')
    /* 760 of room now, so the panel takes its full width rather than all of it. */
    expect(pop.style.width).toBe('560px')
  })

  it('does not read a height resize as a row that scrolled away', () => {
    sized()
    windowed()
    /* The dialog is min(680px, 88vh) and centred, so a shorter window moves the
       row vertically without anything scrolling. The panel follows; the guard's
       baseline has to follow with it, or the next scroll compares against where
       the row used to be. That scroll is the likely one: the model list in this
       panel is its own scroller and the listener is on the document in capture
       phase, so choosing a model reaches it. */
    let top = 200
    const row = anchored(top)
    row.getBoundingClientRect = () => ({ top, bottom: top + 30, left: 700, right: 900, width: 200, height: 30, x: 700, y: top, toJSON: () => ({}) }) as DOMRect
    const { closes } = draw({ anchor: row })
    top = 140
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(closes).toEqual([])
    document.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(closes, 'the row has not moved since the panel was re-placed').toEqual([])
    /* A real scroll after that still closes it. */
    top = 60
    document.dispatchEvent(new Event('scroll', { bubbles: true }))
    expect(closes).toEqual([1])
  })

  it('leaves an unanchored panel where the caller put it', () => {
    sized()
    draw()
    const pop = screen.getByRole('dialog') as HTMLDivElement
    expect(pop.style.position).toBe('')
  })
})
