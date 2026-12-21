/* The prose renderer: an answer's markdown becomes the HTML the transcript,
 * the file viewer and the replay all paint. A pure function in the bundle
 * rather than a component -- it has no state, no DOM and no lifecycle, and
 * every caller hands it a string and puts the result somewhere itself.
 *
 * Three seams, all through the prose source: whether a string is a path that
 * can actually be opened, what a markdown link's local target resolves to, and
 * what opening one does. Everything else here is layout. This file only says
 * which strings earn a chip; the click those chips carry belongs to
 * state/proseChips.ts, which reads the same source.
 */

import { t } from '../i18n/t'
import { sources } from '../state/sources'
import { highlight } from './highlight'
import { mathHtml } from './math'

export interface ProseTarget {
  p: string
  dir: boolean
}

export interface ProseSource {
  /* The path a string names, as written, or null when it is not one that can
     be opened. A path that merely looks like one must answer null: a dead link
     is worse than no link -- and so is one that opens onto the wrong root,
     which is why this is not shortened on the way through. */
  pathOf(s: string): string | null
  /* What a markdown link's local target resolves to, or null. */
  linkTargetOf(u: string): ProseTarget | null
  /* What clicking the resulting chip does. Takes the resolved target rather
     than the raw string: the two resolvers above already decided what the
     string was, and re-deciding it at click time is how the two halves drift
     apart. Optional because a source that renders prose nobody can click --
     the transcript's own tests do -- has nothing to say here. */
  open?(target: ProseTarget): void
}

/* The workspace installs this; islands that only want markdown rendered do not.
   Missing, the three affordances it backs -- a backticked path becoming a chip,
   a local link resolving, a click opening it -- simply do not appear, and the
   prose renders. That is a weaker promise than `ds()` makes elsewhere on
   purpose: everywhere else a missing source means the caller cannot do its job,
   while here the job is the markdown and the chips are the extra. Throwing
   instead would mean the knowledge page could not show a .md file unless the
   workspace's own data source happened to be installed. */
const NO_PATHS: ProseSource = { pathOf: () => null, linkTargetOf: () => null }

const source = (): ProseSource => sources.prose || NO_PATHS

const esc = (s: unknown): string =>
  String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string)

/* esc() undone, for the one reader that needs the source rather than the
   markup: the TeX converter. Exactly the four esc() makes, so this is its
   inverse over anything esc() produced. */
const unesc = (s: string): string =>
  s.replace(/&(amp|lt|gt|quot);/g, (_, e: string) =>
    ({ amp: '&', lt: '<', gt: '>', quot: '"' })[e] as string)

/* The shell's copy glyph, carried here rather than reached for: the button
   below is built as a string, and the constant is markup, not behaviour. */
const ICON_CP = '<svg class="ic" width="13" height="13" viewBox="0 0 24 24" fill="none"'
  + ' stroke="currentColor" stroke-width="1.7" aria-hidden="true">'
  + '<rect x="9" y="9" width="11" height="11" rx="2.4"/>'
  + '<path d="M15 5.5A1.5 1.5 0 0 0 13.5 4H6a2 2 0 0 0-2 2v7.5A1.5 1.5 0 0 0 5.5 15"/></svg>'
  + '<svg class="ck" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
  + ' stroke-width="2.1" stroke-linecap="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7"/></svg>'

/* The deliverable chip: what a final answer's "open the folder / read the
   handoff / here is the zip" renders as. A real element with an icon and the
   author's own words, not a mono path chip -- the reader is being handed a
   thing, and the thing's name matters more than where it sits. The path rides
   as fine print so "open the delivery folder" still says which folder. */
function artfChip(rel: string, label: string, isDir: boolean): string {
  const name = rel.split('/').filter(Boolean).pop() || rel
  const text = (label || '').trim() || name
  const d = isDir
    ? 'M3.5 7.5a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2Z'
    : 'M7 3.5h7L19 8.5v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2ZM13.5 4v5h5'
  return `<span class="artf" data-p="${rel}"${isDir ? ' data-d="1"' : ''} role="link" tabindex="0">`
    + `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`
    + `<span class="tx">${text}</span>`
    + (text === name ? '' : `<span class="pn">${name}</span>`)
    + '</span>'
}

/* A list item at any indent. Depth comes from the indent, so a sub-list reads
   as a sub-list instead of landing in the prose as a literal "- ..." line. */
const LI_RE = /^([ \t]*)([-*+]|\d{1,3}[.)])[ \t]+(.*)$/
const TASK_RE = /^\[([ xX])\][ \t]+/

/* Where a newline in the source becomes a newline on screen. A single newline
   inside a paragraph is the model's own wrapping, not a break the reader asked
   for -- honouring it left ragged half-lines everywhere ("GitHub repo:" on one
   line, the url on the next). So lines flow back together, and only these earn
   a break: a blank line (a new paragraph), an explicit hard break (two trailing
   spaces or a backslash), and any block of its own -- a heading, a list, a
   quote, a table, a code card, a rule.
   The joint takes a space only between two ASCII words; between CJK characters
   a space would open a visible hole. */
const BREAK = '<div class="brk"></div>'
const HARD_BR = /(?:[ \t]{2,}|\\)$/
/* The class holds the ideographic space itself: a full-width gap between two
   CJK runs is a character the joint must recognise, not whitespace in the
   source. */
// eslint-disable-next-line no-irregular-whitespace
const CJK = /[　-〿㐀-䶿一-鿿豈-﫿＀-￯]/
/* The two shapes that keep their own line because a run of them IS the layout:
   an enumerated step, and a bolded lead-in. Glued together they read as one
   run-on sentence. */
const KEEP_LINE = /^(?:\*\*|第[一二三四五六七八九十百千两0-9]+[步条点章节项个]?[、.,:：)）]?)/

type Inline = (s: string) => string

function flow(lines: string[], inl: Inline): string {
  return lines.reduce((out, raw, k) => {
    const text = raw.replace(/[ \t]+$/, '').replace(/\\$/, '')
    if (!k) return inl(text)
    const prev = lines[k - 1]!.trimEnd()
    /* A line the author indented by hand is layout -- a command, a snippet the
       model wrote without a fence -- so it keeps its own line. */
    if (HARD_BR.test(lines[k - 1]!) || KEEP_LINE.test(text) || /^(?: {4,}|\t)/.test(raw)) {
      return `${out}<br>${inl(text)}`
    }
    /* Only two CJK characters meeting need no space; anywhere Latin is involved
       the joint would otherwise weld a word to the next one. */
    const gap = CJK.test(prev.slice(-1)) && CJK.test(text.slice(0, 1)) ? '' : ' '
    return out + gap + inl(text)
  }, '')
}

interface Item {
  ind: number
  ord: boolean
  num: number
  task: boolean | null
  text: string[]
}

/* Items carry their own indent, so nesting is rebuilt here rather than by
   recursive parsing: each item swallows the deeper items that follow it. */
function listHtml(items: Item[], inl: Inline): string {
  if (!items.length) return ''
  const base = items[0]!.ind
  const ord = items[0]!.ord
  const tag = ord ? 'ol' : 'ul'
  let out = `<${tag}${ord && items[0]!.num !== 1 ? ` start="${items[0]!.num}"` : ''}>`
  let k = 0
  while (k < items.length) {
    const it = items[k]!
    /* Numbers turning into bullets at the same depth is a new list to a
       reader, so it is one here too. */
    if (it.ind <= base && it.ord !== ord) return `${out}</${tag}>${listHtml(items.slice(k), inl)}`
    k += 1
    const kids: Item[] = []
    while (k < items.length && items[k]!.ind > it.ind) kids.push(items[k++]!)
    const cls = it.task == null ? '' : ` class="tk${it.task ? ' on' : ''}"`
    out += `<li${cls}>${flow(it.text, inl)}${listHtml(kids, inl)}</li>`
  }
  return `${out}</${tag}>`
}

/** An answer as markup: every block `mdBlocks` reads, in order. */
export function md(src: string): string {
  return mdBlocks(src).join('')
}

/* ── the document renderer ────────────────────────────────────────────
   md() draws a chat answer, where a heading is a section break and nothing
   needs an address. A Markdown FILE read in the viewer is a document instead:
   its headings are an outline, its footnotes are links, and a `#anchor` the
   author wrote resolves inside the same text. That is the same markdown plus
   the three things an addressable document needs, so it is the same parser
   given a context rather than a second parser. */

export interface DocHeading {
  id: string
  label: string
  level: number
}

export interface MdDocument {
  html: string
  headings: DocHeading[]
}

interface DocContext {
  prefix: string
  /** label -> the definition text, from the source's own `[^label]: ...`. */
  notes: Map<string, string>
  /** label -> the number the first reference gave it. */
  numbers: Map<string, number>
  /** Labels in the order their first reference met them. */
  order: string[]
  /** The slug or label a link writes -> the id this document gave it. */
  targets: Map<string, string>
  used: Set<string>
  headings: DocHeading[]
}

/* A heading's label as an id: letters, marks, numbers, spaces and the two
   joiners stay, a run of space becomes one dash. Unicode-aware because a
   document is written in the reader's language. */
const slugOf = (label: string): string =>
  label.toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, '')
    .replace(/\s+/g, '-')
    .replace(/^-+|-+$/g, '') || 'section'

/* A heading's label as it reads on screen: the inline markup a reader never
   sees in a word, removed before the slug or the outline is built. */
const plainText = (label: string): string => label
  .replace(/`([^`]+)`/g, '$1')
  .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
  .replace(/[*_~]+/g, '')
  .trim()

const uniqueId = (ctx: DocContext, base: string): string => {
  let key = base
  for (let n = 1; ctx.used.has(key); n++) key = `${base}-${n}`
  ctx.used.add(key)
  return key
}

/* The footnote definitions lifted out of the source, and the source without
   them: a definition is not a paragraph where it was written, it is the note
   its reference names. Continuation lines are the indented lines under it. */
function splitNotes(src: string): { body: string; notes: Map<string, string> } {
  const lines = src.split('\n')
  const notes = new Map<string, string>()
  const body: string[] = []
  /* A fence is code, and a code sample may show the footnote syntax it is
     demonstrating: only a line outside a fence is a definition. */
  let fence: { mark: string; size: number } | null = null
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!
    if (fence) {
      const close = /^[ \t]*(`{3,}|~{3,})[ \t]*$/.exec(line)
      if (close && close[1]![0] === fence.mark && close[1]!.length >= fence.size) fence = null
      body.push(line)
      continue
    }
    const open = /^[ \t]*(`{3,}|~{3,})/.exec(line)
    if (open) {
      fence = { mark: open[1]![0]!, size: open[1]!.length }
      body.push(line)
      continue
    }
    const m = /^\[\^([^\]\s]+)\]:[ \t]*(.*)$/.exec(line)
    if (!m) {
      body.push(line)
      continue
    }
    const parts = [m[2]!]
    while (i + 1 < lines.length && /^(?: {2,}|\t)\S/.test(lines[i + 1]!)) parts.push(lines[++i]!.trim())
    notes.set(m[1]!, parts.join(' ').trim())
  }
  return { body: body.join('\n'), notes }
}

/**
 * A Markdown file as a document: the markup a reader sees, plus the outline
 * its headings make. `prefix` keeps the ids from colliding with the page the
 * document is drawn in; `footnotesLabel` is the catalogue's word for the
 * section the notes are collected under.
 */
export function mdDocument(src: string, prefix = 'mdoc', footnotesLabel = 'Footnotes'): MdDocument {
  const { body, notes } = splitNotes(src)
  const ctx: DocContext = {
    prefix,
    notes,
    numbers: new Map(),
    order: [],
    targets: new Map(),
    used: new Set(),
    headings: [],
  }
  const rendered = blocks(body, ctx)

  let start = 0
  const out: string[] = []
  if (rendered[0] && /^<h1\b/.test(rendered[0])) {
    const intro = [rendered[0]!]
    start = 1
    if (rendered[1]?.startsWith('<p>')) {
      intro.push(rendered[1]!)
      start = 2
    }
    out.push(`<header class="workspace-md-intro">${intro.join('')}</header>`)
  }
  const levelOf = (block: string): number => Number(/^<h([1-6])\b/.exec(block)?.[1] ?? 0)
  const rest = rendered.slice(start)
  const sectionLevel = rest.reduce((min, block) => {
    const level = levelOf(block)
    return level ? Math.min(level, min) : min
  }, 7)

  /* A heading at the document's own top level opens a section; everything
     under it, until the next one, is that section's body. The paper wrapper
     is what the reading column's width and its type are set on. */
  let paper: string[] | null = null
  const close = (): void => {
    if (paper) out.push(`<div class="workspace-md-paper">${paper.join('')}</div></section>`)
    paper = null
  }
  for (const block of rest) {
    if (levelOf(block) === sectionLevel) {
      close()
      out.push(`<section class="workspace-md-section">${block}`)
      paper = []
    } else {
      if (!paper) {
        paper = []
        out.push('<section class="workspace-md-section">')
      }
      paper.push(block)
    }
  }
  close()

  const order = [...ctx.order]
  if (order.length) {
    const inl = makeInline(ctx)
    const items = order.map((label, k) => {
      const n = k + 1
      return `<li id="${prefix}-fn-${n}">${inl(notes.get(label) ?? '')}`
        + ` <a class="workspace-md-back" href="#${prefix}-fnref-${n}" role="doc-backlink">↩</a></li>`
    })
    const id = `${prefix}-${uniqueId(ctx, 'footnotes')}`
    const label = footnotesLabel
    ctx.headings.push({ id, label, level: 2 })
    out.push(
      `<section class="workspace-md-section workspace-md-notes">`
      + `<h2 id="${id}" data-mh="${esc(label)}" tabindex="-1">${esc(label)}</h2>`
      + `<div class="workspace-md-paper"><ol>${items.join('')}</ol></div></section>`
    )
  }

  /* Every `#fragment` the document wrote is resolved to the id it was given,
     after the whole text is known: a link may name a heading below it. */
  const html = out.join('').replace(/href="#([^"]+)"/g, (whole, ref: string) => {
    let key = ref
    try {
      key = decodeURIComponent(ref)
    } catch {
      /* A fragment that is not percent-encoded is already the key. */
    }
    const id = ctx.targets.get(key) ?? ctx.targets.get(key.toLowerCase())
    return id ? `href="#${id}"` : whole
  })
  return { html, headings: ctx.headings }
}

function makeInline(doc?: DocContext): Inline {
  /* Only http(s) is turned into a link, and the scheme is matched literally --
     an answer that mentions a URL should be openable, but nothing in the text
     gets to choose the scheme. The match is limited to the ASCII characters a
     URL may contain, so CJK prose running straight up against the URL with no
     space ends the match; a trailing ASCII stop is not swallowed either. */
  const link = (s: string): string => s.replace(/https?:\/\/[\w\-.~:/?#[\]@!$&'()*+,;=%]+/g, (u) => {
    /* esc() has already run, so a quote or an angle bracket AROUND the url is
       now an entity whose every character is legal inside one. Cut there --
       but not at the '&' of a real query string, which is '&amp;'. */
    const stop = u.replace(/&(?:quot|gt|lt|#\d+);?[\s\S]*$/, '')
    const rest = u.slice(stop.length)
    /* A closing paren belongs to the url when the url opened one:
       .../Foo_(bar) is one link, "(see https://a.com/x)" is not. */
    const paired = (stop.match(/\(/g) || []).length >= (stop.match(/\)/g) || []).length
    const tail = (new RegExp(paired ? '[.,;:!?\'"\\]}]+$' : '[.,;:!?\'")\\]}]+$').exec(stop) || [''])[0]!
    const url = tail ? stop.slice(0, -tail.length) : stop
    return `<a href="${url}" target="_blank" rel="noreferrer noopener">${url}</a>${tail}${rest}`
  })
  /* Backticks are the author's own signal that this is a value, not prose, so
     the path test only ever runs inside them -- guessing at bare words in a
     sentence would turn ordinary text into fake links. */
  const codeSpan = (s: string): string => {
    const rel = source().pathOf(s)
    if (!rel) return `<code>${s}</code>`
    return `<code class="pth" data-p="${rel}" role="link" tabindex="0">${s}</code>`
  }
  /* esc() FIRST, always: every attribute built below (href, data-p) relies on
     a literal quote already being an entity by the time it gets there.
     Then code spans and links are set aside as placeholders before emphasis and
     autolinking run -- otherwise a glob in backticks pairs its own stars with
     the next bold in the line, and the bare-url pass reaches into an href it
     just built. Everything comes back at the end. */
  const inl: Inline = (s) => {
    const held: string[] = []
    const keep = (html: string): string => `\u0001${held.push(html) - 1}\u0001`
    let t_ = esc(s).replace(/`([^`]+)`/g, (_, c: string) => keep(codeSpan(c)))
    /* A footnote reference is numbered by the order the document meets it,
       not by where its definition sits: the note a reader is sent to is the
       one it names, and two references to one note share its number. */
    if (doc) t_ = t_.replace(/\[\^([^\]\s]+)\]/g, (whole: string, label: string) => {
      if (!doc.notes.has(label)) return whole
      let n = doc.numbers.get(label)
      const first = n == null
      if (n == null) {
        n = doc.numbers.size + 1
        doc.numbers.set(label, n)
        doc.order.push(label)
      }
      /* One id per note, on the reference its backlink returns to: a repeated
         reference keeps the number but not a second copy of the id. */
      return keep(`<a class="workspace-md-ref"${first ? ` id="${doc.prefix}-fnref-${n}"` : ''}`
        + ` href="#${doc.prefix}-fn-${n}" role="doc-noteref">${n}</a>`)
    })
    /* TeX, held out whole like a code span and for the same reason: `a_1` and
       `x*y` inside a formula are not emphasis, and the passes below would eat
       the underscores and pair the stars with the next bold in the line.
       After the code spans, so a dollar sign inside backticks stays a dollar
       sign. `esc()` has already run, so the four entities it makes are turned
       back before the TeX is read -- `<`, `>` and `&` are ordinary characters
       in mathematics, and the converter is owed the source as written. A run
       it cannot read is put back exactly as it came.

       What counts as a formula is the rule the markdown extensions settled on,
       and it is there to keep money out: no space just inside either dollar,
       no digit just after the closing one, and an escaped dollar opens
       nothing. Without it "it costs $5 and $10 total" set "5 and" as
       mathematics, which is a sentence models write far more often than they
       write a formula. The leading character is matched rather than looked
       behind, and handed back, so the shipped pass needs no lookbehind. The
       dollar is a character class rather than a backslash escape on purpose:
       escaped, it is immediately followed by the group's paren, and those two
       characters together are the page's own "reach for an element" helper.
       The gate that counts those reaches reads the file as text, so the
       escaped spelling registers as one. */
    /* The display pair first, or the single-dollar rule below would match the
       inner two of `$$x$$` and leave the outer two standing as text.

       Set inline, not displayed, and this is the one place the two spellings
       part: a pair standing alone on its line is a block and never reaches
       here, so what does reach here has a sentence around it. Setting it
       displayed put it on a line of its own and broke that sentence in three
       -- the words before, the formula, the words after. Where it was written
       is what says which it is. */
    t_ = t_.replace(/(^|[^\\])[$][$]([^\n]+?)[$][$]/g, (whole: string, lead: string, tex: string) => {
      const html = mathHtml(unesc(tex), false)
      return html ? lead + keep(html) : whole
    })
    t_ = t_.replace(/(^|[^\\])[$]([^\s$][^$\n]*?[^\s$]|[^\s$])[$](?!\d)/g,
      (whole: string, lead: string, tex: string) => {
        const html = mathHtml(unesc(tex), false)
        return html ? lead + keep(html) : whole
      })
    /* [text](target) is the form a model writes far more often than a bare url.
       http(s) becomes a link, a workspace path becomes the usual chip, and any
       other target is dropped -- a dead link is worse than plain text. */
    t_ = t_.replace(/!?\[([^\]\n]*)\]\(([^\s)]+)\)/g, (_, tx: string, u: string) => {
      if (/^https?:\/\//.test(u)) {
        /* The destination rides as the shared hover pill's label
           (state/tooltip.ts reads data-tip) when the words on screen do not
           already say it -- "[#1504](https://.../pull/1504)" shows the number,
           and the pill is where the address is read before committing to the
           click. A label that IS the address needs no pill: it is already
           staring at the reader. No data-tip-wrap: the pointer's pill wraps a
           long address by itself once its content overflows the room, and a
           focus-raised pill wraps the whole label, so no native title rides
           beside data-tip -- it would pop a second tooltip over the pill.
           The destination also rides aria-description for readers who cannot
           use the pill. */
        const tip = tx && tx !== u ? ` data-tip="${u}" aria-description="${u}"` : ''
        return keep(`<a href="${u}"${tip} target="_blank" rel="noreferrer noopener">${tx || u}</a>`)
      }
      /* A `#fragment` is the document pointing inside itself: it is kept as an
         anchor, and mdDocument resolves it once every heading has an id. */
      if (doc && u.startsWith('#')) return keep(`<a href="${u}">${tx || u}</a>`)
      /* A local target is a deliverable being handed over, so it renders as
         one: the author's words on a chip that opens the thing. codeSpan(u)
         here used to throw the label away and show the raw path instead. */
      const hit = source().linkTargetOf(u)
      return hit ? keep(artfChip(hit.p, tx, hit.dir)) : (tx || u)
    })
    t_ = t_.replace(/~~([^~]+)~~/g, '<del>$1</del>')
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/(^|[^\w*])\*([^\s*][^*]*)\*(?![\w*])/g, '$1<em>$2</em>')
    /* \x01 is the pipeline's own placeholder: a run held out of the markdown
       pass and put back after it, so it cannot be a character the source
       carries. */
    // eslint-disable-next-line no-control-regex
    return link(t_).replace(/\u0001(\d+)\u0001/g, (_, k: string) => held[+k]!)
  }
  return inl
}

/**
 * An answer as markup, one string per top-level block (a paragraph, a list,
 * a listing, a table), each holding exactly one element. A streamed reply
 * only ever grows at its end, so a caller that keeps the blocks it already
 * drew only has to redraw from the first one that changed.
 */
export function mdBlocks(src: string): string[] {
  return blocks(src)
}

/* The one block scanner: an answer with no context, a document with one. A
   context is what addresses what it draws -- a heading's id and label, a
   footnote reference's link, a local `#anchor` kept rather than dropped. */
function blocks(src: string, doc?: DocContext): string[] {
  const inl = makeInline(doc)
  const L = src.split('\n')
  const o: string[] = []
  let i = 0
  while (i < L.length) {
    const l = L[i]!
    /* Display TeX, which is a block for the same reason a fenced code block is:
       it opens and closes on its own lines and everything between is one run
       taken verbatim, not prose to be read for emphasis and links. Scanned
       before the fence because the two never overlap and this is the cheaper
       test. An opener with no closer is not a formula -- a lone `$$` in an
       answer is a dollar sign the author typed -- so it falls through to the
       paragraph scanner below and is drawn as what it is. */
    const one = /^[ \t]*[$][$]([^]*?)[$][$][ \t]*$/.exec(l)
    const open = /^[ \t]*[$][$][ \t]*$/.test(l)
    if (one || open) {
      /* Both spellings, because models write both and a report tends to pick
         one and keep it: the formula alone on its line between its own pair of
         markers, and the whole thing on one line. Reading only the first left
         a document written in the second with its formulas set inline and a
         stray marker on each side of every one. */
      let tex = one ? one[1]! : ''
      let end = i
      if (!one) {
        let j = i + 1
        while (j < L.length && !/^[ \t]*[$][$][ \t]*$/.test(L[j]!)) j++
        /* An opener with no closer is not a formula -- a lone pair of markers
           is punctuation the author typed -- so it falls through to the
           paragraph scanner and is drawn as what it is. */
        if (j >= L.length) { tex = '' } else { tex = L.slice(i + 1, j).join('\n'); end = j }
      }
      if (tex.trim()) {
        const html = mathHtml(tex, true)
        /* Unreadable: the source, in a shape the reader can at least copy. */
        o.push(html ? `<div class="mathblk">${html}</div>` : `<pre>${esc(tex)}</pre>`)
        i = end + 1
        continue
      }
    }
    /* Indentation is allowed on the fence: a fenced block inside a list item is
       something models write constantly, and anchoring at column 0 left it in
       the prose as literal backtick lines. The body is dedented by the fence's
       own indent, never past its content. */
    const fen = /^([ \t]*)(`{3,}|~{3,})/.exec(l)
    if (fen) {
      const pad = fen[1]!.length
      const mark = fen[2]![0]!
      const bars = fen[2]!.length
      const flat = (s: string): string => (s.slice(0, pad).trim() ? s : s.slice(pad))
      /* What closes this block, and nothing else: the same marker, at least as
         many of it, carrying no info string, and not indented deeper than the
         opener. A model demonstrating markdown nests a ```bash inside a
         ```markdown -- taking that inner fence as the closer spills the rest of
         the answer into the prose with a stray ``` in it. */
      const closes = (s: string): boolean => {
        const m = new RegExp(`^([ \\t]*)(\\${mark}{${bars},})[ \\t]*$`).exec(s)
        return !!m && m[1]!.replace(/\t/g, '    ').length <= pad + 3
      }
      /* Only an info string that looks like a language name earns a header --
         anything else would put junk in the label. */
      const info = l.trim().slice(bars).trim().split(/\s+/)[0]!
      const lang = /^[\w+#.-]{1,16}$/.test(info) ? info : ''
      const lines: string[] = []
      i++
      while (i < L.length && !closes(L[i]!)) lines.push(flat(L[i++]!))
      const closed = i < L.length
      i++
      /* A command is there to be run somewhere else, so it gets a one-click
         copy rather than asking the reader to sweep-select it by hand. The
         button carries no payload: the click reads the block's text, which
         is the escaped source already on screen. */
      /* A fence holding nothing but one URL or one path is a value the model
         wrapped out of habit, not a listing: a card with a copy button around a
         single link is the wrong shape for it. Render it as the value it is. */
      const only = lines.length === 1 ? lines[0]!.trim() : ''
      if (/^https?:\/\/\S+$/.test(only) || (only && !/\s/.test(only) && source().pathOf(only))) {
        o.push(`<p>${inl(/^https?:/.test(only) ? only : '`' + only + '`')}</p>`)
        continue
      }
      const cp = `<button class="cbcp" type="button" data-tip="${esc(t('gui.code.copy'))}"`
        + ` aria-label="${esc(t('gui.code.copy'))}">${ICON_CP}</button>`
      /* Coloured when the fence names a language the highlighter reads, and
         the text as it was otherwise: the spans carry the same characters, so
         the copy button's read of the block is the source either way.
         Only once the fence has closed: a streamed answer repaints on every
         frame, and a listing still growing is new source each time, so the
         highlighter's cache never answers and every frame re-colours the whole
         block -- for a few hundred lines that is longer than the frame. */
      const body = lines.join('\n')
      const pre = `<pre>${(lang && closed && highlight(body, lang)) || esc(body)}</pre>`
      o.push(lang
        ? `<div class="cblk lang"><div class="cbhd"><span class="cblang">${esc(lang)}</span>${cp}</div>${pre}</div>`
        : `<div class="cblk">${pre}${cp}</div>`)
      continue
    }
    if (/^\|/.test(l) && /^\|[\s:|-]+\|/.test(L[i + 1] || '')) {
      /* An escaped pipe stays inside its cell: splitting on the raw character
         tears the row, and a torn row is a wrong table (a regex alternation or
         a shell pipeline in a cell is enough to trigger it). */
      /* eslint-disable no-control-regex -- \x01 stands in for an escaped pipe */
      const cut = (r: string): string[] => r.replace(/\\\|/g, '\u0001').replace(/^\||\|$/g, '')
        .split('|').map((c) => c.trim().replace(/\u0001/g, '|'))
      /* eslint-enable no-control-regex */
      const h = cut(l)
      i += 2
      const b: string[][] = []
      while (i < L.length && /^\|/.test(L[i]!)) b.push(cut(L[i++]!))
      o.push(`<div class="tw"><table><thead><tr>${h.map((c) => `<th>${inl(c)}</th>`).join('')}</tr></thead><tbody>${
        b.map((r) => `<tr>${r.map((c) => `<td>${inl(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`)
      continue
    }
    /* Heading depth caps at two visual levels: chat answers are short, and a
       six-deep outline in a message column reads as noise. # and ## share the
       section size; everything deeper shares the subsection size.
       A document keeps the level it was written at, and is given the address
       its outline and its own `#links` point at. */
    const h = /^(#{1,6})\s+(.*)/.exec(l)
    if (h) {
      const level = h[1]!.length
      if (doc) {
        const label = plainText(h[2]!)
        const key = slugOf(label)
        const id = `${doc.prefix}-${uniqueId(doc, key)}`
        doc.targets.set(key, id)
        if (label) doc.targets.set(label.toLowerCase(), id)
        if (label) doc.headings.push({ id, label, level })
        o.push(`<h${level} id="${id}"${label ? ` data-mh="${esc(label)}"` : ''} tabindex="-1">`
          + `${inl(h[2]!)}</h${level}>`)
      } else {
        const tag = level <= 2 ? 'h2' : 'h3'
        o.push(`<${tag}>${inl(h[2]!)}</${tag}>`)
      }
      i++
      continue
    }
    if (/^>\s?/.test(l)) {
      const q: string[] = []
      while (i < L.length && /^>\s?/.test(L[i]!)) q.push(L[i++]!.replace(/^>\s?/, ''))
      o.push(`<blockquote>${flow(q, inl)}</blockquote>`)
      continue
    }
    /* A "---" the model wrote between sections is a break, and it should read as
       one -- but drawn as a rule, and models write a lot of them, an answer ends
       up striped with full-width lines. Leaving it as literal "---" was wrong
       too. So it becomes the thing it means: a wider gap, no ink. Runs of them
       collapse into one. */
    if (/^ {0,3}(-{3,}|\*{3,}|_{3,})[ \t]*$/.test(l)) {
      if (o[o.length - 1] !== BREAK) o.push(BREAK)
      i++
      continue
    }
    if (LI_RE.test(l)) {
      const items: Item[] = []
      while (i < L.length) {
        const m = LI_RE.exec(L[i]!)
        if (m) {
          /* A checklist is a list of states, so the mark renders as one -- the
             answer is already written, there is nothing here to toggle. */
          const tk = TASK_RE.exec(m[3]!)
          items.push({
            ind: m[1]!.replace(/\t/g, '    ').length,
            ord: /\d/.test(m[2]!),
            num: parseInt(m[2]!, 10) || 1,
            task: tk ? tk[1] !== ' ' : null,
            text: [tk ? m[3]!.slice(tk[0].length) : m[3]!],
          })
          i++
          continue
        }
        /* An indented fence is a block that belongs to the item, not more of its
           text: breaking here hands it to the fence scanner. */
        if (/^[ \t]*(?:```|~~~)/.test(L[i]!)) break
        /* And a displayed formula on its own line, for exactly the same reason
           and by the same route. Without this the scanner below took all three
           lines of the open-formula-close spelling as item text and handed
           them to the inline pass one at a time, where a bare pair of markers
           matches nothing -- so the item showed the delimiters and the source.
           Both spellings break, so a formula standing alone under an item is a
           block wherever it is written; a pair inside a sentence is not this
           shape and is still read inline, because an item's own line is
           claimed by the item rule above before it reaches here. */
        if (/^[ \t]*[$][$]([^]*?[$][$][ \t]*)?$/.test(L[i]!)) break
        /* A blank line between items is a spacing habit, not the end of the
           list: only a blank followed by something that is not an item closes
           it. Getting this wrong splits one list into several <ul>s, which
           shows up as double gaps between the items. */
        if (!L[i]!.trim() && (LI_RE.test(L[i + 1] || '') || /^[ \t]+\S/.test(L[i + 1] || ''))) {
          /* A blank line before a continuation is the item's second paragraph,
             so the break the author wrote survives the flow join. */
          const cur = items[items.length - 1]
          if (cur && /^[ \t]+\S/.test(L[i + 1] || '')) cur.text[cur.text.length - 1] += '  '
          i++
          continue
        }
        /* An indented line that is not an item continues the one above it --
           but a line indented well past the item's own text is a block the
           author laid out by hand, so it keeps its line. */
        if (items.length && /^[ \t]+\S/.test(L[i]!)) {
          const cur = items[items.length - 1]!
          const deep = L[i]!.replace(/\t/g, '    ').search(/\S/) >= cur.ind + 4
          if (deep) cur.text[cur.text.length - 1] += '  '
          cur.text.push(L[i++]!.trim())
          continue
        }
        break
      }
      o.push(listHtml(items, inl))
      continue
    }
    if (!l.trim()) {
      i++
      continue
    }
    /* The first line is taken unconditionally: a line every block scanner above
       declined -- a table header whose delimiter row has not streamed in yet is
       the one that happens -- still has to be consumed, or this scanner spins on
       it forever with the tab locked up. */
    const p = [L[i++]!]
    while (i < L.length && L[i]!.trim()
      && !/^(#{1,6}\s|>\s?|\||```|~~~| {0,3}(-{3,}|\*{3,}|_{3,})[ \t]*$)/.test(L[i]!)
      && !LI_RE.test(L[i]!)) p.push(L[i++]!)
    o.push(`<p>${flow(p, inl)}</p>`)
  }
  return o
}
