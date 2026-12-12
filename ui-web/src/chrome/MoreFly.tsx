/* The More group of the rail: the row that opens it, and the popover it opens.
 *
 * The strip keeps its length. What is behind the group is not a place the
 * reader goes to every day -- knowledge, and an action once in a while -- so it
 * waits behind one row instead of taking a row of the column of its own.
 *
 * The popover opens beside the column rather than under the row: the group is
 * not part of the list the strip is, and a second list under one row reads as a
 * fold rather than as a group with a door.
 *
 * Every row inside the popover is a .navi row, the same shape as the strip's
 * own: same glyph slot, same label, same lift. One row shape for the whole
 * column.
 *
 * Knowledge is a destination, so its row is marked while its page stands
 * (state/pages.ts lights this group's door) and choosing it shuts the popover
 * and folds the rail under the fold, the way a strip row does. Importing a
 * conversation is an action rather than a destination, so its row marks nothing
 * and leaves the popover standing.
 *
 * While a package is on its way the row names the file, and the group stands
 * open for as long as it does -- that name is the only place the reader can
 * see it, and the popover cannot be folded away from under it.
 */

import { FileImportIcon, Layers01Icon } from '@hugeicons/core-free-icons'
import { useLayoutEffect, useRef, useSyncExternalStore } from 'react'

import { CubeGlyph, Icon } from '../components/Icon'
import * as imported from '../features/imported/store'
import { open as openKnowledge } from '../features/knowledge/store'
import { t } from '../i18n/t'
import * as lang from '../state/lang'
import * as navfly from '../state/navfly'
import * as page from '../state/page'
import * as rail from '../state/rail'

import type { JSX } from 'react'

export function MoreFly(): JSX.Element {
  const s = useSyncExternalStore(navfly.subscribe, navfly.get)
  const at = useSyncExternalStore(page.subscribe, page.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const { busy } = useSyncExternalStore(imported.subscribe, imported.get)
  /* A package on its way keeps the group open whatever the reader did with
     the row before it: the file's name is in here, and it is the only place
     the reader can see it. */
  const open = s.open || busy !== null
  const row = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const wasOpen = useRef(false)
  useLayoutEffect(() => {
    const node = panel.current
    if (open) {
      wasOpen.current = true
      node?.removeAttribute('inert')
      return
    }
    if (wasOpen.current) {
      wasOpen.current = false
      /* The panel is hidden by the stylesheet rather than unmounted, so a row
         focused inside it would drop focus to <body>; the row that opened the
         panel takes it back before the browser does. */
      const active = document.activeElement
      if (active instanceof Node && node?.contains(active)) row.current?.focus()
    }
    /* After the hand-off: inert first would blur the focused row, and the
       check above would find nothing to hand the focus back from. */
    node?.setAttribute('inert', '')
  }, [open])
  const toggle = (): void => {
    if (busy !== null) return
    navfly.toggle()
  }
  /* A destination leaves: the popover shuts on the choice and, under the fold,
     the rail folds with it, the way a strip row's pick does. */
  const goKnowledge = (): void => {
    openKnowledge()
    navfly.close()
    if (!rail.stands()) rail.set(false)
  }
  return (
    <span className="chrome-navfly-anch">
      <button
        className="navi chrome-more"
        id="navMoreBtn"
        ref={row}
        aria-expanded={open}
        aria-haspopup="true"
        aria-controls="chrome-navfly"
        onClick={toggle}
      >
        <Icon icon={Layers01Icon} />
        <span>{t('gui.nav.more')}</span>
      </button>
      <div
        className="chrome-navfly"
        id="chrome-navfly"
        ref={panel}
        data-open={open ? 'true' : 'false'}
        role="dialog"
        aria-label={t('gui.nav.more')}
      >
        <button
          className="navi"
          id="knowledgeBtn"
          aria-current={at === 'knowledgePage' ? 'true' : undefined}
          onClick={goKnowledge}
        >
          <CubeGlyph />
          <span>{t('gui.nav.knowledge')}</span>
        </button>
        <button className="navi" id="harnessBtn" aria-current={at === 'harnessPage' ? 'true' : undefined}
          onClick={() => { page.show('harnessPage'); navfly.close(); if (!rail.stands()) rail.set(false) }}>
          <Icon icon={Layers01Icon} />
          <span>{t('gui.harness.title')}</span>
        </button>
        <button
          className="navi"
          id="importedBtn"
          disabled={busy !== null}
          aria-busy={busy !== null ? true : undefined}
          onClick={() => imported.pick()}
        >
          <Icon icon={FileImportIcon} />
          <span>{busy !== null ? t('gui.nav.importing', { name: busy }) : t('gui.nav.import')}</span>
        </button>
      </div>
    </span>
  )
}
