/**
 * Connections (owner, 2026-12-04): the Claude / ChatGPT connector card on its own page, opened from
 * Menu → Explore → Connections (it used to sit inline at the bottom of the menu). Same shell as the other
 * Explore pages: the shared TabHero title, then the page container.
 */
import { TabHero } from '@/components/layout/TabHero';
import { PageContainer } from '@/components/layout/PageContainer';
import { McpConnectorCard } from '@/components/McpConnectorCard';
import { useI18n } from '@/i18n';

export function ConnectionsPage() {
  const { t } = useI18n();
  return (
    <>
      <TabHero title={t('Connections')} />
      <PageContainer flush className="py-5 md:py-6">
        <div className="rounded-xl border border-border/70 overflow-hidden">
          <McpConnectorCard />
        </div>
      </PageContainer>
    </>
  );
}
