import { useStore } from '@nanostores/react'
import { type ReactElement } from 'react'

import { VersionHero } from '@/components/update-status'
import { VersionDetails } from '@/components/version-details'
import { $desktopVersion } from '@/store/updates'

import { SettingsContent } from './primitives'
import { UninstallSection } from './uninstall-section'
import { useSettingDeepLink } from './use-setting-deep-link'

interface AboutSettingsProps {
  subpage?: string
}

export function AboutSettings({ subpage }: AboutSettingsProps = {}): ReactElement {
  useSettingDeepLink('about', page => subpage === undefined || page === subpage)

  if (subpage === 'uninstall') {
    return (
      <SettingsContent>
        <UninstallSection />
      </SettingsContent>
    )
  }

  return <AppUpdatesSettings includeUninstall={subpage === undefined} />
}

interface AppUpdatesSettingsProps {
  includeUninstall: boolean
}

function AppUpdatesSettings({ includeUninstall }: AppUpdatesSettingsProps): ReactElement {
  const version = useStore($desktopVersion)

  return (
    <SettingsContent>
      <VersionHero version={version} />
      {version && <VersionDetails version={version} />}
      {includeUninstall && <UninstallSection />}
    </SettingsContent>
  )
}
