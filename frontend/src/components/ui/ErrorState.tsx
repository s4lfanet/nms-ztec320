import { AlertCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';

interface ErrorStateProps {
  title?: string;
  message?: string;
  onRetry?: () => void;
}

export function ErrorState({ title, message, onRetry }: ErrorStateProps) {
  const { t } = useTranslation();
  return (
    <div className="empty-state">
      <div className="empty-state-icon text-danger">
        <AlertCircle size={22} />
      </div>
      <p className="empty-state-title">{title ?? t('common.loadFailed')}</p>
      <p className="empty-state-desc">{message ?? t('common.loadFailedHint')}</p>
      {onRetry && (
        <button onClick={onRetry} className="btn-accent mt-4">
          {t('common.retry')}
        </button>
      )}
    </div>
  );
}
