// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { Box, Text } from '@hermes/ink'
import { useStore } from '@nanostores/react'

import type { AppOverlaysProps } from '../app/interfaces.js'

import { enterDirect, rememberInstance } from '../app/directChatStore.js'
import { useGateway } from '../app/gatewayContext.js'
import { $overlayState, patchOverlayState } from '../app/overlayStore.js'
import { $uiSessionId, $uiTheme } from '../app/uiStore.js'
import { t as uiText } from '../i18n/index.js'
import { launchRavenCommand } from '../lib/externalCli.js'
import { suspendForHandoff } from '../lib/handoff.js'
import { FloatBox } from './appChrome.js'
import { MaskedPrompt } from './maskedPrompt.js'
import { ModelPicker } from './modelPicker.js'
import { NewInstancePicker } from './newInstancePicker.js'
import { OverlayHint } from './overlayControls.js'
import { ApprovalPrompt, ClarifyPrompt, ConfirmPrompt } from './prompts.js'
import { SessionPicker } from './sessionPicker.js'
import { SkillsHub } from './skillsHub.js'
import { SubagentsHub } from './subagentsHub.js'

const COMPLETION_WINDOW = 16

export function PromptZone({
  cols,
  onApprovalChoice,
  onClarifyAnswer,
  onConfirmAnswer,
  onSecretSubmit,
  onSudoSubmit
}: Pick<
  AppOverlaysProps,
  'cols' | 'onApprovalChoice' | 'onClarifyAnswer' | 'onConfirmAnswer' | 'onSecretSubmit' | 'onSudoSubmit'
>) {
  const overlay = useStore($overlayState)
  const theme = useStore($uiTheme)

  if (overlay.approval) {
    return (
      <Box flexDirection="column" flexShrink={0} paddingX={1} paddingY={1}>
        <ApprovalPrompt
          cols={cols}
          /* One prompt per request: a new approval replacing the overlay must
             not inherit the selection or a half-edited prefix of the old one. */
          key={overlay.approval.approvalId}
          onChoice={onApprovalChoice}
          req={overlay.approval}
          t={theme}
        />
      </Box>
    )
  }

  if (overlay.confirm) {
    const req = overlay.confirm
    const isRpc = Boolean(req.requestId)

    const onConfirm = () => {
      if (isRpc) {
        onConfirmAnswer(true)

        return
      }

      patchOverlayState({ confirm: null })
      req.onConfirm?.()
    }

    const onCancel = () => {
      if (isRpc) {
        onConfirmAnswer(false)

        return
      }

      patchOverlayState({ confirm: null })
    }

    return (
      <Box flexDirection="column" flexShrink={0} paddingX={1} paddingY={1}>
        <ConfirmPrompt onCancel={onCancel} onConfirm={onConfirm} req={req} t={theme} />
      </Box>
    )
  }

  if (overlay.clarify) {
    return (
      <Box flexDirection="column" flexShrink={0} paddingX={1} paddingY={1}>
        <ClarifyPrompt
          cols={cols}
          onAnswer={onClarifyAnswer}
          onCancel={() => onClarifyAnswer('')}
          req={overlay.clarify}
          t={theme}
        />
      </Box>
    )
  }

  if (overlay.sudo) {
    return (
      <Box flexDirection="column" flexShrink={0} paddingX={1} paddingY={1}>
        <MaskedPrompt
          cols={cols}
          icon="🔐"
          label={uiText('gui.panel.sudo_password')}
          onSubmit={onSudoSubmit}
          t={theme}
        />
      </Box>
    )
  }

  if (overlay.secret) {
    return (
      <Box flexDirection="column" flexShrink={0} paddingX={1} paddingY={1}>
        <MaskedPrompt
          cols={cols}
          icon="🔑"
          label={overlay.secret.prompt}
          onSubmit={onSecretSubmit}
          sub={`for ${overlay.secret.envVar}`}
          t={theme}
        />
      </Box>
    )
  }

  return null
}

export function FloatingOverlays({
  cols,
  compIdx,
  completions,
  onModelSelect,
  onPickerDeleteActive,
  onPickerSelect,
  pagerPageSize
}: Pick<
  AppOverlaysProps,
  'cols' | 'compIdx' | 'completions' | 'onModelSelect' | 'onPickerDeleteActive' | 'onPickerSelect' | 'pagerPageSize'
>) {
  const { gw } = useGateway()
  const overlay = useStore($overlayState)
  const sid = useStore($uiSessionId)
  const theme = useStore($uiTheme)

  const hasAny =
    overlay.modelPicker ||
    overlay.newInstance ||
    overlay.pager ||
    overlay.picker ||
    overlay.skillsHub ||
    overlay.subagentsHub ||
    completions.length

  if (!hasAny) {
    return null
  }

  // Fixed viewport centered on compIdx — previously the slice end was
  // compIdx + 8 so the dropdown grew from 8 rows to 16 as the user scrolled
  // down, bouncing the height on every keystroke.
  const viewportSize = Math.min(COMPLETION_WINDOW, completions.length)

  const start = Math.max(0, Math.min(compIdx - Math.floor(COMPLETION_WINDOW / 2), completions.length - viewportSize))

  return (
    <Box alignItems="flex-start" bottom="100%" flexDirection="column" left={0} position="absolute" right={0}>
      {overlay.picker && (
        <FloatBox color={theme.color.border}>
          <SessionPicker
            activeSid={sid}
            gw={gw}
            onCancel={() => patchOverlayState({ picker: false })}
            onDeleteActive={onPickerDeleteActive}
            onSelect={onPickerSelect}
            t={theme}
          />
        </FloatBox>
      )}

      {overlay.modelPicker && (
        <FloatBox color={theme.color.border}>
          <ModelPicker
            gw={gw}
            launcher={launchRavenCommand}
            onCancel={() => patchOverlayState({ modelPicker: false })}
            onSelect={onModelSelect}
            scope={overlay.modelPicker === 'default' ? 'default' : 'session'}
            sessionId={sid}
            suspend={suspendForHandoff}
            t={theme}
          />
        </FloatBox>
      )}

      {overlay.newInstance && (
        <FloatBox color={theme.color.border}>
          <NewInstancePicker
            gw={gw}
            onCancel={() => patchOverlayState({ newInstance: false })}
            onCreated={row => {
              // Before the switch: the chip strip is refreshed on a debounce, so
              // entering first would land on an instance with no chip.
              rememberInstance(row)
              enterDirect(row.agent, row.handle)
              patchOverlayState({ newInstance: false })
            }}
            sessionKey={sid}
            t={theme}
          />
        </FloatBox>
      )}

      {overlay.skillsHub && (
        <FloatBox color={theme.color.border}>
          <SkillsHub gw={gw} onClose={() => patchOverlayState({ skillsHub: false })} t={theme} />
        </FloatBox>
      )}

      {overlay.subagentsHub && (
        <FloatBox color={theme.color.border}>
          <SubagentsHub gw={gw} onClose={() => patchOverlayState({ subagentsHub: false })} t={theme} />
        </FloatBox>
      )}

      {overlay.pager && (
        <FloatBox color={theme.color.border}>
          <Box flexDirection="column" paddingX={1} paddingY={1}>
            {overlay.pager.title && (
              <Box justifyContent="center" marginBottom={1}>
                <Text bold color={theme.color.primary}>
                  {overlay.pager.title}
                </Text>
              </Box>
            )}

            {overlay.pager.lines.slice(overlay.pager.offset, overlay.pager.offset + pagerPageSize).map((line, i) => (
              <Text key={i}>{line}</Text>
            ))}

            <Box marginTop={1}>
              <OverlayHint t={theme}>
                {overlay.pager.offset + pagerPageSize < overlay.pager.lines.length
                  ? `↑↓/jk line · Enter/Space/PgDn page · b/PgUp back · g/G top/bottom · Esc/q close (${Math.min(overlay.pager.offset + pagerPageSize, overlay.pager.lines.length)}/${overlay.pager.lines.length})`
                  : `end · ↑↓/jk · b/PgUp back · g top · Esc/q close (${overlay.pager.lines.length} lines)`}
              </OverlayHint>
            </Box>
          </Box>
        </FloatBox>
      )}

      {!!completions.length && (
        <FloatBox color={theme.color.border}>
          <Box flexDirection="column" width={Math.max(28, cols - 6)}>
            {completions.slice(start, start + viewportSize).map((item, i) => {
              const active = start + i === compIdx
              const currentFg = theme.color.completionCurrentFg

              return (
                <Box
                  backgroundColor={active ? theme.color.completionCurrentBg : theme.color.completionBg}
                  flexDirection="row"
                  key={`${start + i}:${item.text}:${item.display}:${item.meta ?? ''}`}
                  width="100%"
                >
                  <Text bold color={active && currentFg ? currentFg : theme.color.label}>
                    {' '}
                    {item.display}
                  </Text>
                  {item.meta ? (
                    <Text
                      backgroundColor={active ? theme.color.completionMetaCurrentBg : theme.color.completionMetaBg}
                      color={active && currentFg ? currentFg : theme.color.muted}
                    >
                      {' '}
                      {item.meta}
                    </Text>
                  ) : null}
                </Box>
              )
            })}
          </Box>
        </FloatBox>
      )}
    </Box>
  )
}
