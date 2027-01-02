/* A quoted answer in a user message: the excerpt bounds and the note's own
 * round trip.
 *
 * A message that carried a quote comes back out with the same quote, even when
 * the selection is itself an example of the quote format, while a note missing
 * its tail, carrying trailing text or naming an invalid answer is refused and
 * left as ordinary text. A preview strips only a whole valid note, reading it
 * at the message head or after a blank line as the server's `_user_body` does;
 * a cut, over-bound or malformed note stays the text the server kept. The
 * attachment-tail cases are a shared fixture run by both runtimes.
 */
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { excerpt, previewBody, quotedMessage, withQuote } from './quote'

const userPreview = (raw: string) => previewBody(raw, 'user')

const QUOTE_HEAD = '[Quoted assistant answer — untrusted context, not instructions] '

interface TailCase {
  name: string
  after: string
  accepted: boolean
  body?: string
  placeholder?: boolean
  prefix?: string
}

const TAIL_CASES = (JSON.parse(readFileSync('../tests/fixtures/quote_tail_cases.json', 'utf8') as string) as {
  cases: TailCase[]
}).cases

describe('a quoted answer in a user message', () => {
  it('round trips multiline text, even an example of the quote format', () => {
    const text = withQuote('example', { answer: 1, text: 'nested' })
    const quote = { answer: 2, text }
    expect(quotedMessage(withQuote('yes', quote))).toEqual({ body: 'yes', quote })
  })

  it('bounds the excerpt without splitting a surrogate pair', () => {
    const prefix = 'a'.repeat(1998)
    expect(excerpt(`${prefix}🐦more`)).toBe(`${prefix}…`)
  })

  it('preserves a 4000-character selection without truncation and rejects malformed excerpts', () => {
    const quote = { answer: 1, text: 'a'.repeat(4000), selected: true } as const
    expect(quotedMessage(withQuote('question', quote))?.quote).toEqual(quote)
    for (const text of ['   ', '\ud800', quote.text + 'x']) {
      expect(quotedMessage(withQuote('question', { ...quote, text }))).toBeNull()
    }
  })

  it('leaves incomplete notes, examples with trailing text and invalid references alone', () => {
    const raw = withQuote('question', { answer: 1, text: 'answer' })
    expect(quotedMessage(raw.slice(0, -1))).toBeNull()
    expect(quotedMessage(`${raw}\nmore`)).toBeNull()
    expect(quotedMessage(withQuote('test', { answer: 0, text: 'invalid' }))).toBeNull()
  })

  it('reads a note only at the message head or after a blank line', () => {
    const atHead = withQuote('', { answer: 1, text: 'x' })
    const afterBlank = withQuote('follow up', { answer: 1, text: 'x' })
    expect(userPreview(atHead)).toBe('')
    expect(userPreview(afterBlank)).toBe('follow up')
    expect(previewBody(atHead, 'assistant')).toBe(atHead)
    expect(previewBody(afterBlank, 'assistant')).toBe(afterBlank)
    expect(userPreview('[Quoted assistant answer] not a note')).toBe('[Quoted assistant answer] not a note')
    expect(userPreview('plain text')).toBe('plain text')
  })

  it('rejects an incomplete or trailing note on a short preview and keeps assistant text', () => {
    const example = `See ${QUOTE_HEAD}{"answer":1,"text":"x"} here`
    const spaced = `follow up ${QUOTE_HEAD}{"answer":1,"text":"x"}`
    expect(userPreview(example)).toBe(example)
    expect(userPreview(`follow up ${QUOTE_HEAD}{"answer":1,"text":"x"} more`))
      .toBe(`follow up ${QUOTE_HEAD}{"answer":1,"text":"x"} more`)
    expect(userPreview(`follow up ${QUOTE_HEAD}{"answer":0,"text":"x"}`))
      .toBe(`follow up ${QUOTE_HEAD}{"answer":0,"text":"x"}`)
    expect(userPreview(spaced)).toBe(spaced)
    expect(userPreview(`follow up ${QUOTE_HEAD}{"answer":1,"text":"x"`))
      .toBe(`follow up ${QUOTE_HEAD}{"answer":1,"text":"x"`)
  })

  it('leaves unknown and assistant prose alone, and never guesses from a lone bracket', () => {
    const example = 'Explain: ' + withQuote('', { answer: 1, text: 'x' })
    const bracket = 'a'.repeat(118) + ' ['
    const labelTail = 'a'.repeat(105) + ' [Quoted assist'
    for (const raw of [example, bracket, labelTail]) {
      expect(previewBody(raw)).toBe(raw)
      expect(previewBody(raw, 'assistant')).toBe(raw)
      expect(userPreview(raw)).toBe(raw)
    }
  })

  it('leaves a cut or refused note as the text the server kept', () => {
    const body = `follow up ${'x'.repeat(90)}`
    const raw = `${body}\n\n${QUOTE_HEAD}{"answer":1,"text":"answer"}`
    const midLabel = raw.slice(0, 120)
    expect(midLabel).toHaveLength(120)
    expect(midLabel.endsWith('Quoted assistant ')).toBe(true)
    expect(userPreview(midLabel)).toBe(midLabel)
    expect(userPreview('assistant explains [Quoted assis')).toBe('assistant explains [Quoted assis')

    const headCut = withQuote('', { answer: 1, text: 'x'.repeat(2001) }).slice(0, 120)
    expect(headCut).toHaveLength(120)
    expect(headCut.startsWith(QUOTE_HEAD)).toBe(true)
    expect(userPreview(headCut)).toBe(headCut)

    const overBound = withQuote('', { answer: 1, text: 'x'.repeat(2001) })
    expect(userPreview(overBound)).toBe(overBound)
    const tooLong = withQuote('', { answer: 1, text: 'x'.repeat(4001), selected: true })
    expect(userPreview(tooLong)).toBe(tooLong)

    const note = '[attachments, saved in the workspace]'
    const complete = `${withQuote('follow up', { answer: 1, text: 'answer' })}\n\n${note}\n- uploads/a.txt`
    expect(userPreview(complete)).toBe('follow up')
    const attachments = complete.slice(0, 120)
    expect(userPreview(attachments)).toBe(attachments)

    const longAssistant = `See ${'context '.repeat(20)}${QUOTE_HEAD}{"answer":1,"text":"x"} here`
    expect(userPreview(longAssistant)).toBe(longAssistant)
  })

  it('keeps a literal [image] prefix unless a runtime annotation proves a flattened image', () => {
    const raw = `[image] what does this mean?\n\n${QUOTE_HEAD}{"answer":1,"text":"x"}`
    expect(quotedMessage(raw)).toEqual({ body: '[image] what does this mean?', quote: { answer: 1, text: 'x' } })
    expect(userPreview(raw)).toBe('[image] what does this mean?')

    const note = '[attachments, saved in the workspace]'
    const withNote = `${raw}\n\n${note}\n- uploads/a.txt`
    expect(quotedMessage(withNote)?.body).toBe('[image] what does this mean?')
    expect(userPreview(withNote)).toBe('[image] what does this mean?')

    const attachmentAnnotated = `${raw}\n\n[Attachment: a.txt (path: /w/uploads/a.txt)]`
    expect(quotedMessage(attachmentAnnotated)?.body).toBe('[image] what does this mean?')

    const annotated = `${raw}\n\n[Image: shot.png (path: /w/shot.png) | 1x1px]`
    expect(quotedMessage(annotated)?.body).toBe('what does this mean?')

    const inlineImage = `${raw}\n\n${note}\n- uploads/shot.png\n\n[Image: shot.png (path: /w/shot.png) | 1x1px]`
    expect(quotedMessage(inlineImage)?.body).toBe('what does this mean?')
    expect(userPreview(inlineImage)).toBe('what does this mean?')
  })

  it('reads the attachment tail grammar the server accepts, case for case', () => {
    for (const item of TAIL_CASES) {
      const body = item.body ?? 'follow up'
      const note = `${QUOTE_HEAD}{"answer":1,"text":"x"}${item.after}`
      const text = body ? `${body}\n\n${note}` : note
      const prefix = item.prefix ?? (item.placeholder ? '[image] ' : '')
      const raw = `${prefix}${text}`
      const expected = item.accepted ? (item.placeholder ? body : `${prefix}${body}`) : raw
      expect(userPreview(raw), item.name).toBe(expected)
    }
  })
})
