/* The composer dock: the shell src/page.html used to carry as markup -- the two
 * raven bands, the sheet rack, the card with the field and the bar under it, and
 * the popovers that hang off that bar.
 *
 * The bar is three things: the "+" and the "@" (what goes with the message),
 * one segment holding the permission chip, the model chip and the context ring
 * (what runs the session), then the send button -- plus the environment chip
 * the page is served hidden and the meter. The sub-agent tier is a row of the
 * picker the model chip opens, not a chip of its own. The element order, the ids and the classes are what
 * src/test/__golden__/region-app.txt records. The band has to stay one stable
 * node: the composer hangs a ResizeObserver and a MutationObserver on it
 * (features/composer/mount.tsx), and a node rebuilt per render would lose both.
 *
 * Each of the four small popovers is a child of an anchor wrapper (`.chrome-anch`)
 * around its own chip, and the stylesheet hangs it off that chip's top edge --
 * or, for the two in the segment, off the segment's, right edges lined up.
 * lib/popover.ts clamps each popover horizontally to the room when it opens,
 * and every row keeps a plain onClick because the tree never leaves the
 * container React delegates from. The model picker is the exception -- it is a
 * body-level layer (features/model/ModelPicker.tsx) and measures the chip
 * itself.
 *
 * Words go through t(key) where the markup carries a key; #permName, #envName
 * and #modelName carry none because each is the property of whoever fills it
 * (./PermChip.tsx, state/envChip.ts, ./ModelChip.tsx).
 *
 * Six of the children are files of their own, because each renders the whole
 * of a store: the "+" and its menu (./PlusMenu.tsx), the workspace chip and
 * its popover (./WorkdirChip.tsx, ./WorkdirPopover.tsx), the permission chip
 * and its popover (./PermChip.tsx, ./PermPopover.tsx), the context ring and
 * the popover it opens (./CtxChip.tsx, ./CtxPopover.tsx) and the model chip
 * (./ModelChip.tsx). Their place in the bar below is the page's, which is the
 * one thing about them this file still decides.
 *
 * What this does NOT own, though it renders the elements:
 *   - textarea#ta. It stays uncontrolled and its four listeners stay native
 *     (features/composer/mount.tsx installs them by id, which resolves because
 *     the page's root commits before that runs): a component owning the field
 *     would re-render a text area the reader is typing into, and React's own
 *     onKeyDown could not see an IME composition the way the native handler
 *     does. The writes to .value and .placeholder are the composer store's for
 *     the same reason (its drafts, its send, its slash commands, its two-state
 *     placeholder).
 *   - div#atts, which is not in the markup: it exists only once something is
 *     staged and the composer inserts it before .field. React never re-orders
 *     these children, so a node put between two of them stays between them.
 *     The one that comes and goes, the Task Board's Move on bar, is inserted
 *     before .field as well, so the two only ever trade places with each
 *     other.
 *   - the live turn row's host (features/composer/mount.tsx), inserted between
 *     #sheetRack and .dock-in while a turn or delegated work is live and
 *     removed when neither is. It is not in the markup so the served skeleton
 *     and its goldens stay as they are.
 *   - the children of #sheetRack, #queued and #slashList. Each is shared
 *     ground: the sheet rack and the composer's own roots fill them, and
 *     page.css reads `.dock .sheets:has(>*)` off the rack, so it renders with
 *     no children at all rather than a placeholder.
 *   - #go's icon and disabled state, #meter's text (the composer store),
 *     #envName's label (state/envChip.ts), and #slashPop's data-open and inert.
 * Each of those is still exactly one writer of the value it writes, and React
 * cannot undo any of them: it renders each as the constant the page was served
 * with, and it diffs against the props it rendered last rather than against the
 * document, so a value it never changes is a value it never writes again.
 */

import { useRef, useSyncExternalStore } from 'react'

import * as composer from '../features/composer/store'
import { MoveOnBar } from '../features/tasks/MoveOnBar'
import { t } from '../i18n/t'
import { usePopoverFit } from '../lib/popover'
import * as lang from '../state/lang'
import { At } from './AtMenu'
import { CtxChip } from './CtxChip'
import { CtxPopover } from './CtxPopover'
import { ModelChip } from './ModelChip'
import { PermChip } from './PermChip'
import { PermPopover } from './PermPopover'
import { Plus } from './PlusMenu'
import { QuickTasks } from './Welcome'

import type { JSX } from 'react'

/* The card: the queued rows, the writing line and the bar under it. The
   staged-attachment tray goes between the first two at runtime. */
function DockIn(): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  const slashOpen = useSyncExternalStore(composer.subscribe, () => composer.get().slashOpen)
  const slashRef = useRef<HTMLDivElement>(null)
  usePopoverFit(slashRef, slashOpen, 'start')
  return (
    <div className="dock-in">
      {/* The height seam: dragged from the card's top edge between the field's
          resting height and half the visual viewport (features/composer/store.ts).
          No interior of its own. */}
      <div
        className="chrome-composer-grip"
        id="composerGrip"
        role="separator"
        aria-orientation="horizontal"
        data-tip={lang.attr('gui.composer.resize')}
        aria-label={lang.attr('gui.composer.resize')}
      />
      <div className="queued" id="queued" />
      {/* The Task Group the next message moves on, while one is picked. */}
      <MoveOnBar />
      <div className="field">
        <textarea id="ta" rows={1} placeholder={t('gui.composer_ph')} />
      </div>
      {/* One bar under a clean writing line: actions and identity on
           the left, session state and the send button on the right --
           nothing shares the row the reader types in. */}
      <div className="under">
        {/* A file or a deck template, behind one button (src/chrome/PlusMenu.tsx);
            then what the conversation is pointed at -- the folder it runs in
            and the bases it may search -- behind another (src/chrome/AtMenu.tsx).
            The folder a conversation settled on it says beside its title
            instead, where it cannot be changed. */}
        <Plus />
        <At />
        <span className="chip" id="envChip" hidden><span className="led" /><span id="envName">Local</span></span>
        <span className="meter" id="meter" />
        {/* What runs the session, as one segment beside send: the permission
            (its glyph; the name is its hover pill), the model and the context
            ring. Both popovers hang off the segment rather than their chips. */}
        <span className="chrome-seg">
          <span className="chrome-anch">
            <PermChip />
            <PermPopover />
          </span>
          {/* The sub-agent tier is a row of the picker this chip opens
              (features/model/ModelPicker.tsx), not a chip of its own. */}
          <ModelChip />
          <span className="chrome-anch">
            <CtxChip />
            <CtxPopover />
          </span>
        </span>
        <button className="go" id="go" disabled aria-label={lang.attr('gui.send')} />
      </div>

      <div ref={slashRef} className="pop slash" id="slashPop" data-open="false" inert role="listbox" aria-label={lang.attr('gui.commands')}>
        <div className="hd"><span className="lab">{t('gui.session_commands')}</span></div>
        <div id="slashList" />
      </div>
    </div>
  )
}

/* The band and its children: the empty sheet rack and the composer card keep
   the order page.html had them, and QuickTasks is the welcome screen's starter
   prompt row appended after the card. The band has to stay one node: the
   composer watches it for every reason its height changes. The rack is handed
   over empty, which is load-bearing: `.dock .sheets:has(> *)` is what gives
   the stack its frost, so an empty rack has to be an element with no children
   rather than a wrapper around none. */
export function Dock(): JSX.Element {
  return (
    <div className="dock">
      {/* Sheets stack here, above the composer card and apart from it:
           each is its own floating glass card over the transcript, not a
           strip embedded in the box the user types in. */}
      <div className="sheets" id="sheetRack" />
      <DockIn />
      <QuickTasks />
    </div>
  )
}
