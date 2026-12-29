// @vitest-environment happy-dom
/* The overlay room: the box a floating layer may occupy, read from the window
 * and the bars the active column keeps on screen. */
import { afterEach, describe, expect, it } from 'vitest'

import { OVERLAY_EDGE, overlayRoom } from './room'

function box(el: HTMLElement, r: { top: number; left: number; width: number; height: number }): void {
  const rect = { ...r, right: r.left + r.width, bottom: r.top + r.height, x: r.left, y: r.top, toJSON: () => ({}) }
  el.getBoundingClientRect = () => rect as DOMRect
  el.getClientRects = () => [rect as unknown as DOMRect] as unknown as DOMRectList
}

function viewport(width: number, height: number): void {
  Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: width })
  Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: height })
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('the overlay room', () => {
  it('is the window less the edge on every side', () => {
    viewport(1000, 800)
    expect(overlayRoom(null)).toEqual({
      top: OVERLAY_EDGE, left: OVERLAY_EDGE, right: 1000 - OVERLAY_EDGE, bottom: 800 - OVERLAY_EDGE,
    })
  })

  it('clears visible phone tabs on module pages and chats without a dock, except under a veil', () => {
    viewport(390, 800)
    document.body.innerHTML = '<div class="chrome-tabs"></div><div class="chat"></div><div class="page" data-open="true"></div>'
    const tabs = document.querySelector<HTMLElement>('.chrome-tabs')!
    const page = document.querySelector<HTMLElement>('.page')!
    const chat = document.querySelector<HTMLElement>('.chat')!
    box(tabs, { top: 712, left: 12, width: 366, height: 56 })
    box(chat, { top: 0, left: 0, width: 390, height: 800 })
    expect(overlayRoom(page).bottom).toBe(712 - OVERLAY_EDGE)
    expect(overlayRoom(chat).bottom).toBe(712 - OVERLAY_EDGE)
    chat.style.setProperty('--lift', '180px')
    expect(overlayRoom(chat).bottom).toBe(620 - OVERLAY_EDGE)
    tabs.style.visibility = 'hidden'
    expect(overlayRoom(page).bottom).toBe(800 - OVERLAY_EDGE)
    tabs.style.visibility = 'visible'
    document.body.insertAdjacentHTML('beforeend', '<div class="veil" data-open="true"></div>')
    expect(overlayRoom(page).bottom).toBe(800 - OVERLAY_EDGE)
  })

  it('also keeps clear of the chat header and the docked bottom in the chat column', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="chat"><div class="top"></div></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    chat.style.setProperty('--lift', '120px')
    const anchor = document.createElement('button')
    chat.appendChild(anchor)
    box(anchor, { top: 400, left: 300, width: 60, height: 24 })
    const room = overlayRoom(anchor)
    expect(room.top).toBe(52 + OVERLAY_EDGE)
    expect(room.bottom).toBe(800 - 120 - OVERLAY_EDGE)
  })

  it('does not treat a control standing in the bar as covered by it', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="chat"><div class="top"><button id="inTop"></button></div><div class="dock"><button id="inDock"></button></div></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const dock = document.querySelector('.dock') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    box(dock, { top: 650, left: 0, width: 1000, height: 150 })
    chat.style.setProperty('--lift', '150px')
    const inTop = document.getElementById('inTop') as HTMLElement
    const inDock = document.getElementById('inDock') as HTMLElement
    box(inTop, { top: 10, left: 10, width: 24, height: 24 })
    box(inDock, { top: 700, left: 300, width: 24, height: 24 })
    expect(overlayRoom(inTop).top).toBe(OVERLAY_EDGE)
    expect(overlayRoom(inDock).bottom).toBe(800 - OVERLAY_EDGE)
  })

  it('keeps a Box anchor clear of the chat header and dock even inside them', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="chat"><div class="top"></div><div class="dock"></div></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const dock = document.querySelector('.dock') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    box(dock, { top: 650, left: 0, width: 1000, height: 150 })
    chat.style.setProperty('--lift', '150px')
    expect(overlayRoom({ top: 10, left: 10, right: 34, bottom: 34 }).top).toBe(52 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 700, left: 300, right: 324, bottom: 724 }).bottom).toBe(800 - 150 - OVERLAY_EDGE)
  })

  it('keeps a Box anchor clear of the page and workspace headers even inside them', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="page" data-open="true"><header></header></div>'
    const page = document.querySelector('.page') as HTMLElement
    const head = page.querySelector('header') as HTMLElement
    box(page, { top: 0, left: 0, width: 1000, height: 800 })
    box(head, { top: 0, left: 0, width: 1000, height: 60 })
    expect(overlayRoom({ top: 10, left: 300, right: 332, bottom: 42 }).top).toBe(60 + OVERLAY_EDGE)

    document.body.innerHTML = '<div class="split"><div class="ws"><div class="ws-top"></div></div></div>'
    const ws = document.querySelector('.ws') as HTMLElement
    const wsTop = document.querySelector('.ws-top') as HTMLElement
    box(ws, { top: 0, left: 560, width: 440, height: 800 })
    box(wsTop, { top: 0, left: 560, width: 440, height: 54 })
    expect(overlayRoom({ top: 10, left: 580, right: 612, bottom: 42 }).top).toBe(54 + OVERLAY_EDGE)
  })

  it('measures a Box anchor against both edges of a module page', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="page" data-open="true"><header></header></div>'
    const page = document.querySelector('.page') as HTMLElement
    const head = page.querySelector('header') as HTMLElement
    box(page, { top: 0, left: 200, width: 700, height: 800 })
    box(head, { top: 0, left: 200, width: 700, height: 60 })
    const windowRoom = {
      top: OVERLAY_EDGE, left: OVERLAY_EDGE, right: 1000 - OVERLAY_EDGE, bottom: 800 - OVERLAY_EDGE,
    }
    expect(overlayRoom({ top: 120, left: 200, right: 232, bottom: 152 }).top).toBe(60 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 120, left: 869, right: 901, bottom: 152 }).top).toBe(60 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 120, left: 100, right: 132, bottom: 152 })).toEqual(windowRoom)
    expect(overlayRoom({ top: 120, left: 880, right: 912, bottom: 152 })).toEqual(windowRoom)
    expect(overlayRoom({ top: 120, left: 869, right: 902, bottom: 152 })).toEqual(windowRoom)
  })

  it('keeps a rail control on the window bounds rather than the chat column', () => {
    viewport(1000, 800)
    document.body.innerHTML = '<div class="chat"><div class="top"></div></div><div class="rail"></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    box(chat, { top: 0, left: 264, width: 736, height: 800 })
    box(top, { top: 0, left: 264, width: 736, height: 52 })
    const rail = document.querySelector('.rail') as HTMLElement
    box(rail, { top: 30, left: 10, width: 24, height: 24 })
    expect(overlayRoom(rail).top).toBe(OVERLAY_EDGE)
  })

  it('keeps a settings-dialog trigger on the window bounds over the chat column', () => {
    viewport(1000, 800)
    document.body.innerHTML =
      '<div class="chat"><div class="top"></div></div>' +
      '<div class="veil setveil" data-open="true"><button id="inSet"></button></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    chat.style.setProperty('--lift', '146px')
    const inSet = document.getElementById('inSet') as HTMLElement
    box(inSet, { top: 400, left: 300, width: 32, height: 32 })
    const windowRoom = {
      top: OVERLAY_EDGE, left: OVERLAY_EDGE, right: 1000 - OVERLAY_EDGE, bottom: 800 - OVERLAY_EDGE,
    }
    expect(overlayRoom(inSet)).toEqual(windowRoom)
    /* A measured box while the veil is open belongs to the dialog too. */
    expect(overlayRoom({ top: 400, left: 300, right: 332, bottom: 432 })).toEqual(windowRoom)
  })

  it('keeps a module-page control on the window bounds while a veil is open', () => {
    viewport(1000, 800)
    document.body.innerHTML =
      '<div class="page" data-open="true"><header></header><button id="pageBtn"></button></div>' +
      '<div class="veil" data-open="true"></div>'
    const page = document.querySelector('.page') as HTMLElement
    const head = page.querySelector('header') as HTMLElement
    const pageBtn = document.getElementById('pageBtn') as HTMLElement
    box(page, { top: 0, left: 0, width: 1000, height: 800 })
    box(head, { top: 0, left: 0, width: 1000, height: 60 })
    box(pageBtn, { top: 400, left: 300, width: 32, height: 32 })
    expect(overlayRoom(pageBtn)).toEqual({
      top: OVERLAY_EDGE, left: OVERLAY_EDGE, right: 1000 - OVERLAY_EDGE, bottom: 800 - OVERLAY_EDGE,
    })
  })

  it('keeps a workspace panel control clear of its pinned header', () => {
    viewport(1000, 800)
    document.body.innerHTML =
      '<div class="split"><div class="chat"><div class="top"></div></div>' +
      '<aside class="ws"><div class="ws-top"></div><div class="ws-body"><button id="wsBtnIn"></button></div></aside></div>'
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const ws = document.querySelector('.ws') as HTMLElement
    const wsTop = document.querySelector('.ws-top') as HTMLElement
    const inBody = document.getElementById('wsBtnIn') as HTMLElement
    box(chat, { top: 0, left: 0, width: 560, height: 800 })
    box(top, { top: 0, left: 0, width: 560, height: 52 })
    box(ws, { top: 0, left: 560, width: 440, height: 800 })
    box(wsTop, { top: 0, left: 560, width: 440, height: 54 })
    box(inBody, { top: 200, left: 600, width: 32, height: 32 })
    expect(overlayRoom(inBody).top).toBe(54 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 200, left: 600, right: 632, bottom: 232 }).top).toBe(54 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 200, left: 100, right: 132, bottom: 232 }).top).toBe(52 + OVERLAY_EDGE)
    const inTop = document.createElement('button')
    wsTop.appendChild(inTop)
    box(inTop, { top: 10, left: 580, width: 24, height: 24 })
    expect(overlayRoom(inTop).top).toBe(OVERLAY_EDGE)
  })

  it('keeps a module page control clear of the visible PageBar and exempts controls in it', () => {
    viewport(1000, 800)
    document.body.innerHTML =
      '<div class="page" data-open="true"><header></header>' +
      '<div class="work"><div class="wrap"><div class="page-bar"><button id="barBtn"></button></div></div></div>' +
      '<button id="bodyBtn"></button></div>'
    const page = document.querySelector('.page') as HTMLElement
    const strip = page.querySelector('header') as HTMLElement
    const bar = page.querySelector('.page-bar') as HTMLElement
    const barBtn = document.getElementById('barBtn') as HTMLElement
    const bodyBtn = document.getElementById('bodyBtn') as HTMLElement
    box(page, { top: 0, left: 0, width: 1000, height: 800 })
    box(strip, { top: 0, left: 0, width: 1000, height: 20 })
    box(bar, { top: 44, left: 26, width: 948, height: 33 })
    box(barBtn, { top: 50, left: 40, width: 60, height: 24 })
    box(bodyBtn, { top: 120, left: 300, width: 32, height: 32 })
    expect(overlayRoom(bodyBtn).top).toBe(77 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 120, left: 300, right: 332, bottom: 152 }).top).toBe(77 + OVERLAY_EDGE)
    expect(overlayRoom(barBtn).top).toBe(20 + OVERLAY_EDGE)
  })

  it('keeps a standalone preview and a desk pane clear of their visible headers', () => {
    viewport(1000, 800)
    document.body.innerHTML =
      '<div class="workspace-preview"><header class="workspace-preview-head"><button id="previewBtn"></button></header>' +
      '<div class="workspace-preview-body"><button id="previewBody"></button></div></div>'
    const previewHead = document.querySelector('.workspace-preview-head') as HTMLElement
    const previewBtn = document.getElementById('previewBtn') as HTMLElement
    const previewBody = document.getElementById('previewBody') as HTMLElement
    box(previewHead, { top: 0, left: 0, width: 1000, height: 52 })
    box(previewBtn, { top: 14, left: 900, width: 24, height: 24 })
    box(previewBody, { top: 120, left: 300, width: 32, height: 32 })
    expect(overlayRoom(previewBody).top).toBe(52 + OVERLAY_EDGE)
    expect(overlayRoom(previewBtn).top).toBe(OVERLAY_EDGE)

    document.body.innerHTML =
      '<section class="desk-pane"><header><span class="pane-head"><button id="paneBtn"></button></span></header>' +
      '<div class="desk-pane-body"><button id="paneBody"></button></div></section>'
    const pane = document.querySelector('.desk-pane') as HTMLElement
    const paneHead = pane.querySelector('header') as HTMLElement
    const paneBtn = document.getElementById('paneBtn') as HTMLElement
    const paneBody = document.getElementById('paneBody') as HTMLElement
    box(pane, { top: 100, left: 40, width: 500, height: 400 })
    box(paneHead, { top: 100, left: 40, width: 500, height: 48 })
    box(paneBtn, { top: 110, left: 60, width: 24, height: 24 })
    box(paneBody, { top: 300, left: 60, width: 32, height: 32 })
    expect(overlayRoom(paneBody).top).toBe(148 + OVERLAY_EDGE)
    expect(overlayRoom({ top: 300, left: 60, right: 92, bottom: 332 }).top).toBe(148 + OVERLAY_EDGE)
    expect(overlayRoom(paneBtn).top).toBe(OVERLAY_EDGE)
  })
})
