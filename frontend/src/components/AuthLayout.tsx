import { type ReactNode } from 'react';
import { Radio } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { cn } from '../lib/utils';
import { FiberNetwork } from './FiberNetwork';

interface AuthLayoutProps {
  children: ReactNode;
  brandName: string;
  logoUrl?: string | null;
  onBack?: () => void;
}

function BrandMark({ brandName, logoUrl }: { brandName: string; logoUrl?: string | null }) {
  return (
    <div className={cn(
      'w-10 h-10 rounded-[var(--radius-sm)] flex items-center justify-center overflow-hidden border border-brd shrink-0',
      logoUrl ? 'bg-white p-1.5' : 'bg-accent/10',
    )}>
      {logoUrl
        ? <img src={logoUrl} alt={brandName} className="w-full h-full object-contain" />
        : <Radio size={20} className="text-accent" aria-hidden="true" />}
    </div>
  );
}

function Brand({ brandName, logoUrl }: { brandName: string; logoUrl?: string | null }) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center gap-3">
      <BrandMark brandName={brandName} logoUrl={logoUrl} />
      <div className="min-w-0">
        <div className="text-lg font-semibold tracking-tight truncate text-tx1">{brandName}</div>
        <div className="text-xs text-tx3">{t('login.tagline')}</div>
      </div>
    </div>
  );
}

/** Halaman masuk: ilustrasi serat optik hidup di kiri (layar lebar), form polos di kanan. */
export function AuthLayout({ children, brandName, logoUrl }: AuthLayoutProps) {
  return (
    <div className="auth-shell min-h-screen md:grid md:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] bg-[var(--bg-primary)] text-tx1">
      {/* Panel ilustrasi: layar lebar saja */}
      <div className="auth-art relative hidden md:block overflow-hidden">
        <FiberNetwork fit="meet" className="absolute inset-0 w-full h-full" />
        <div className="relative p-10"><Brand brandName={brandName} logoUrl={logoUrl} /></div>
      </div>

      {/* HP/tablet: pita ilustrasi di atas form (bagian OLT sampai ODP, cahaya tetap mengalir) */}
      <div className="auth-art relative md:hidden h-[280px] overflow-hidden">
        <FiberNetwork fit="meet" viewBox="0 -70 640 460" className="fiber-fade absolute inset-0 w-full h-full" />
        <div className="relative p-4"><Brand brandName={brandName} logoUrl={logoUrl} /></div>
      </div>

      <div className="flex items-start md:items-center justify-center p-4 pt-6 md:pt-4 md:min-h-screen">
        <div className="w-full max-w-sm">
          {children}
        </div>
      </div>
    </div>
  );
}
