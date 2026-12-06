import { type ReactNode } from 'react';
import { Radio } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cn } from '../lib/utils';

interface AuthLayoutProps {
  children: ReactNode;
  brandName: string;
  logoUrl?: string | null;
  onBack?: () => void;
}

function BrandMark({ brandName, logoUrl }: { brandName: string; logoUrl?: string | null }) {
  return (
    <div className={cn(
      'w-10 h-10 rounded-md flex items-center justify-center overflow-hidden border border-brd shrink-0',
      logoUrl ? 'bg-white p-1.5' : 'bg-accent/10',
    )}>
      {logoUrl
        ? <img src={logoUrl} alt={brandName} className="w-full h-full object-contain" />
        : <Radio size={20} className="text-accent" aria-hidden="true" />}
    </div>
  );
}

/** Halaman masuk: satu panel polos di tengah — merek, form, selesai. */
export function AuthLayout({ children, brandName, logoUrl }: AuthLayoutProps) {
  const { t } = useTranslation();
  return (
    <div className="auth-shell min-h-screen flex flex-col items-center justify-center p-4 bg-[var(--bg-primary)] text-tx1">
      <div className="w-full max-w-sm">
        <div className="flex items-center gap-3 mb-6">
          <BrandMark brandName={brandName} logoUrl={logoUrl} />
          <div className="min-w-0">
            <div className="text-lg font-semibold tracking-tight truncate">{brandName}</div>
            <div className="text-xs text-tx3">{t('login.tagline')}</div>
          </div>
        </div>
        <div className="auth-panel">
          {children}
        </div>
      </div>
    </div>
  );
}
