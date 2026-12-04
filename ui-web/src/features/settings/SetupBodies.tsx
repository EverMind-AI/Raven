/* The onboarding wizard's two step bodies: the settings dialog's own model
   page and web-search controls, drawn without the dialog around them. The
   wizard (src/app/install.ts) renders these inside its own scroll pane and
   drives the store itself -- subscribe/get and refresh() -- the way
   SettingsApp.tsx does for the dialog; nothing here opens or closes the
   dialog, and neither pane owns a source.ts call of its own. */
import { useSyncExternalStore } from 'react'

import { t } from '../../i18n/t'
import * as lang from '../../state/lang'
import { Card, Chip, InlineErr, Row, Rov } from './Fields'
import { Providers } from './providers/Providers'
import { RoleRows, Roles } from './providers/Roles'
import { SetupWait } from './Skeletons'
import { FETCH_KEYLESS, SEARCH_KEYLESS, WEB_VENDOR, WEB_VENDOR_LABEL, WEB_VENDOR_URL, borrowedKey, legacyKey, str, vendorKey, webKeyReady, webVendor } from './source'
import * as store from './store'
import { KeyRow, VendorSelect } from './WebFields'

import type { JSX } from 'react'

export function ModelStepBody(): JSX.Element {
  const s = useSyncExternalStore(store.subscribe, store.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  return (
    <div className="settings-panel settings-setup" data-section="model" key={s.epoch}>
      {/* Drawn before the payload lands, not after. On the run this step exists
          for -- a fresh install -- there are no providers and no roles set, so
          the unloaded snapshot says exactly what the loaded one will: an empty
          list with its add form, and roles that ask for a provider first. The
          catalogue fills in behind it. A skeleton here would have been a second
          shape for the reader to learn on the way to the same page. */}
      <Providers setup />
      <Roles setup />
      {/* An open add form says it beside its own button: down here it is a
          screen below the field it is about. */}
      <InlineErr text={s.provAdd === null ? s.err : ''} />
    </div>
  )
}

/* The embedding model, for the wizard's data-sync step: an import is embedded
   as it is distilled, so the step asks for it where the reader already is
   rather than sending them back to step one. */
export function MemoryStepBody(): JSX.Element {
  const s = useSyncExternalStore(store.subscribe, store.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  return (
    <div className="settings-panel settings-setup" data-section="memory" key={s.epoch}>
      <RoleRows ids={['embedding']} setup needed />
      <InlineErr text={s.err} />
    </div>
  )
}

export function WebStepBody(): JSX.Element {
  const s = useSyncExternalStore(store.subscribe, store.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const raw = s.snap.raw
  const searchPick = WEB_VENDOR.web_search!
  const fetchPick = WEB_VENDOR.web_fetch!
  const searchVendor = webVendor('web_search', raw)
  const fetchVendor = webVendor('web_fetch', raw)
  const searchReady = webKeyReady('web_search', raw)
  const searchOptional = SEARCH_KEYLESS.has(searchVendor)
  const fetchOptional = FETCH_KEYLESS.has(fetchVendor)
  const fetchReady = webKeyReady('web_fetch', raw)
  const searchBorrowed = !str(raw, vendorKey(searchVendor)) && !!borrowedKey(searchVendor, raw)
  const fetchBorrowed = !str(raw, vendorKey(fetchVendor)) && !!borrowedKey(fetchVendor, raw)
  const searchLabel = searchOptional
    ? `${t('gui.settings.tools.vendor_key', { name: WEB_VENDOR_LABEL[searchVendor] || searchVendor })} · ${t('gui.settings.roles.optional')}`
    : t('gui.settings.tools.vendor_key', { name: WEB_VENDOR_LABEL[searchVendor] || searchVendor })
  const fetchLabel = fetchOptional
    ? `${t('gui.settings.tools.vendor_key', { name: WEB_VENDOR_LABEL[fetchVendor] || fetchVendor })} · ${t('gui.settings.roles.optional')}`
    : t('gui.settings.tools.vendor_key', { name: WEB_VENDOR_LABEL[fetchVendor] || fetchVendor })
  return (
    <div className="settings-panel settings-setup" data-section="tools" key={s.epoch}>
      {s.loaded ? (
        <>
          <Card title={t('gui.settings.setup.web_search')}>
            <Row label={<>
              {t('gui.settings.tools.search_vendor')}{' '}
              <Chip state={searchReady ? 'on' : 'off'}>{searchReady ? t('gui.settings.setup.ready') : t('gui.settings.setup.unset')}</Chip>
            </>}
            >
              <VendorSelect
                label={t('gui.settings.tools.search_vendor')}
                keyName={searchPick.path}
                value={searchVendor}
                opts={searchPick.vendors.map((v) => [v, WEB_VENDOR_LABEL[v] || v])}
              />
            </Row>
            <KeyRow
              label={searchLabel}
              keyName={vendorKey(searchVendor)} legacy={legacyKey('web_search', searchVendor)} url={WEB_VENDOR_URL[searchVendor]} raw={raw}
            />
            {searchOptional && <Row><Rov>{t('gui.settings.setup.search_keyless_hint')}</Rov></Row>}
            {searchBorrowed && <Row><Rov>{t('gui.settings.tools.borrowed_key', { name: WEB_VENDOR_LABEL[searchVendor] || searchVendor })}</Rov></Row>}
          </Card>
          <Card title={t('gui.settings.setup.web_fetch')}>
            <Row label={<>
              {t('gui.settings.tools.fetch_vendor')}{' '}
              <Chip state={fetchReady ? 'on' : 'off'}>{fetchReady ? t('gui.settings.setup.ready') : t('gui.settings.setup.unset')}</Chip>
            </>}
            >
              <VendorSelect
                label={t('gui.settings.tools.fetch_vendor')}
                keyName={fetchPick.path}
                value={fetchVendor}
                opts={fetchPick.vendors.map((v) => [v, WEB_VENDOR_LABEL[v] || v])}
              />
            </Row>
            <KeyRow label={fetchLabel} keyName={vendorKey(fetchVendor)} legacy={legacyKey('web_fetch', fetchVendor)} url={WEB_VENDOR_URL[fetchVendor]} raw={raw} />
            {fetchOptional && <Row><Rov>{t('gui.settings.setup.fetch_keyless_hint')}</Rov></Row>}
            {fetchBorrowed && <Row><Rov>{t('gui.settings.tools.borrowed_key', { name: WEB_VENDOR_LABEL[fetchVendor] || fetchVendor })}</Rov></Row>}
          </Card>
        </>
      ) : (
        <SetupWait step="web" />
      )}
      <InlineErr text={s.err} />
    </div>
  )
}
