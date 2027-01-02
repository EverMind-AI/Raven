/* The model chip in the bar under the field: the provider's mark, the model's
 * display name and a chevron saying a list opens here.
 *
 * Rendered from two stores rather than written by id, which is what the chip
 * was before: the model store says which model this conversation runs on
 * (features/model/store.ts), and features/model/chip.ts's `paint` is bumped by
 * every path that changes what the chip should say without changing the model
 * -- a provider refresh, a language pick -- so the label reads the provider
 * list as it stands. The full id stays on the tooltip, because the row is 12px
 * type with an icon in it and the reader who needs the exact string hovers.
 *
 * The display name is the registry's label where the provider carries one,
 * and the id without its vendor half otherwise -- the same rule the picker's
 * rows follow, so the chip and the row it was picked from say the same thing.
 *
 * The click is the chip's: the picker against the provider list the page
 * really has, and a build with no provider configured is sent to Models first,
 * which is what that guard answers.
 */

import { ArrowDown01Icon } from '@hugeicons/core-free-icons'
import { useRef, useSyncExternalStore } from 'react'

import { Icon } from '../components/Icon'
import { ProviderIcon } from '../components/ProviderMark'
import { TipWrap } from '../components/TipWrap'
import { paint } from '../features/model/chip'
import { openModelsForMissingProvider, retryFailedLoad } from '../features/model/source'
import * as model from '../features/model/store'
import { sameModel } from '../features/model/types'
import { t } from '../i18n/t'

import type { Provider } from '../features/model/types'
import type { JSX } from 'react'


/* The provider serving the current model and the id as that provider spells it,
   or null while no list is installed (the served frame, and a test that never
   installs one).

   By the backend's identity rather than by string, the way the column is built
   (features/model/store.ts): a list mixes ids added by hand with ids the vendor
   reports, so the conversation's spelling and the account's need not match. The
   account's spelling comes back with it because `labels` is keyed by that one --
   looking the label up under the conversation's spelling misses and falls
   through to the raw id. */
function serving(current: string): { provider: Provider; id: string } | null {
  try {
    const rows = model.source().providers()
    const named = model.currentProvider()
    // The catalogue can still belong to the previous session. Another
    // account can list the same ID under an entirely different name.
    for (const p of rows) {
      if (named && p.id !== named) continue
      const id = model.column(p).find((m) => sameModel(p, m, current))
      if (id !== undefined) return { provider: p, id }
    }
    return null
  } catch {
    return null
  }
}

export function ModelChip(): JSX.Element {
  useSyncExternalStore(model.subscribe, model.version)
  useSyncExternalStore(paint.subscribe, paint.get)
  const me = useRef<HTMLButtonElement>(null)
  const current = model.current()
  const status = model.loadStatus()
  const at = status === 'ready' ? serving(current) : null
  const label = status === 'loading' ? t('gui.model.loading')
    : status === 'error' ? t('gui.model.load_failed')
      : status === 'empty' ? t('gui.model.choose')
        : at?.provider.labels?.[at.id]?.label || model.short(current)
  const tip = status === 'error' ? t('gui.model.retry_load') : current
  return (
    <TipWrap tip={tip}>
      <button
        ref={me}
        className="chip model"
        id="modelChip"
        aria-description={tip || undefined}
        disabled={status === 'loading'}
        aria-busy={status === 'loading'}
        aria-haspopup="true"
        aria-expanded={model.openedFrom(me.current) ? 'true' : 'false'}
        onClick={() => {
          if (retryFailedLoad()) return
          if (openModelsForMissingProvider()) return
          if (model.openedFrom(me.current)) model.close()
          else model.open(null)
        }}
      >
        {at ? <ProviderIcon id={at.provider.id} name={at.provider.name} />
          : <span className="chrome-model-logo-slot" aria-hidden="true" />}
        <span id="modelName">{label}</span>
        <span className="chrome-model-caret"><Icon icon={ArrowDown01Icon} size={12} /></span>
      </button>
    </TipWrap>
  )
}
