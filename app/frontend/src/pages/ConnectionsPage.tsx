/**
 * Connections (owner, 2026-12-04): the Claude / ChatGPT connector card on its own page, opened from
 * Menu → Explore → Connections (it used to sit inline at the bottom of the menu).
 */
import { ChevronLeft } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { McpConnectorCard } from '@/components/McpConnectorCard';
import { useI18n } from '@/i18n';

export function ConnectionsPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  return (
    <div className="min-h-full bg-background ui-flat">
      <div className="mx-auto w-full max-w-3xl px-4 md:px-8 pt-16 pb-32 md:pt-8 md:pb-10 space-y-6">
        <button
          onClick={() => navigate(-1)}
          aria-label={t('Back')}
          className="w-11 h-11 rounded-full flex items-center justify-center border border-border/70 bg-card shadow-sm hover:bg-muted transition-colors"
        >
          <ChevronLeft size={18} className="text-foreground" />
        </button>
        <h1 className="text-2xl font-semibold text-foreground">{t('Connections')}</h1>
        <div className="rounded-xl border border-border/70 bg-card shadow-[0_1px_2px_rgb(0_0_0/0.04),0_2px_10px_rgb(0_0_0/0.04)] overflow-hidden">
          <McpConnectorCard />
        </div>
      </div>
    </div>
  );
}
