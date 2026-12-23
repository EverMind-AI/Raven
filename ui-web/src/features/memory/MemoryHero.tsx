/* The banner over the memory page: which store it reads, what the page is,
 * the four counts that are also the kind switch, and the letter figure that
 * re-forms with the kind.
 *
 * Two questions, answered apart. Whether the counts are numbers: only when the
 * store answered them -- `ok: false` sends four zeros that read as loss, so
 * they are dashes. Whether the counts are a switch: only while the pane under
 * them shows the store. A note, a failed read, a panel standing in for the
 * store or a switch in flight leaves no kind to show, so those states disable
 * the switch, mark no kind and hand the figure the nebula. A store whose counts
 * failed but whose list answers keeps its switch: it is the page's only one.
 */

import { t } from '../../i18n/t'
import { tag as langTag } from '../../state/lang'
import { KIND_SHAPE } from './figure'
import { MemoryFigure } from './MemoryFigure'
import { BACKENDS, MEM_KINDS } from './names'
import * as store from './store'

import type { FigShape } from './figure'
import type { JSX } from 'react'

export function heroState(s: store.MemoryState): {
  counts: boolean
  switchable: boolean
  source: string | null
  shape: FigShape
} {
  const switchable = store.paneState(s) === 'store'
  return {
    counts: switchable && s.stats !== null && s.stats.ok !== false,
    switchable,
    source: BACKENDS.find((b) => b.name === s.stats?.backend)?.label ?? null,
    shape: switchable ? KIND_SHAPE[s.kind] : 'nebula',
  }
}

/* The title's italic word is a slot in the sentence rather than a second
   sentence: where it falls is the language's, and a language with no such word
   leaves the slot out. */
function Title(): JSX.Element {
  const [before, after] = t('gui.mem.hero_title').split('{accent}')
  const accent = after === undefined ? '' : t('gui.mem.hero_title_accent')
  return (
    <h3 className="memhero-title">
      {before}
      {accent ? <span className="memhero-accent">{accent}</span> : null}
      {after}
    </h3>
  )
}

export function MemoryHero({ s }: { s: store.MemoryState }): JSX.Element {
  const hero = heroState(s)
  const everme = s.stats?.backend === 'everme'
  return (
    <div className="memhero">
      <div className="memhero-txt">
        {everme ? (
          <div className="memhero-eyebrow" role="status">
            {t(!s.switching && s.stats?.everme_status === 'ready' ? 'gui.mem.everme_connected' : 'gui.mem.src_everme')}
          </div>
        ) : hero.source ? (
          <div className="memhero-eyebrow">{t('gui.mem.hero_eyebrow', { source: t(hero.source) })}</div>
        ) : null}
        <Title />
        <p className="memhero-sub">{t(everme ? 'gui.mem.everme_sub' : 'gui.mem.hero_sub')}</p>
        <div className="memkpis">
          {MEM_KINDS.map((k) => (
            <button
              key={k.kind}
              type="button"
              className="memkpi"
              aria-pressed={hero.switchable && s.kind === k.kind}
              disabled={!hero.switchable}
              onClick={() => store.setKind(k.kind)}
            >
              {!everme ? (
                <span className="memkpi-v">
                  {hero.counts && s.stats ? s.stats[k.stat].toLocaleString(langTag()) : '—'}
                </span>
              ) : null}{' '}
              <span className="memkpi-k">{t(k.tab)}</span>
            </button>
          ))}
        </div>
      </div>
      <MemoryFigure shape={hero.shape} />
    </div>
  )
}
