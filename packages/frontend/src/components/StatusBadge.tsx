import React from 'react';

export type BadgeVariant =
  | 'verified'
  | 'projected'
  | 'forecast'
  | 'warning'
  | 'danger'
  | 'info'
  | 'neutral';

interface StatusBadgeProps {
  label: string;
  variant?: BadgeVariant;
  size?: 'sm' | 'md';
  icon?: React.ReactNode;
  className?: string;
}

const variantStyles: Record<BadgeVariant, { bg: string; text: string; border: string }> = {
  verified: {
    bg: 'bg-emerald-950/40',
    text: 'text-emerald-400',
    border: 'border-emerald-800/50',
  },
  projected: {
    bg: 'bg-cyan-950/40',
    text: 'text-cyan-400',
    border: 'border-cyan-800/50',
  },
  forecast: {
    bg: 'bg-purple-950/40',
    text: 'text-purple-400',
    border: 'border-purple-800/50',
  },
  warning: {
    bg: 'bg-amber-950/40',
    text: 'text-amber-400',
    border: 'border-amber-800/50',
  },
  danger: {
    bg: 'bg-rose-950/40',
    text: 'text-rose-400',
    border: 'border-rose-800/50',
  },
  info: {
    bg: 'bg-blue-950/40',
    text: 'text-blue-400',
    border: 'border-blue-800/50',
  },
  neutral: {
    bg: 'bg-slate-900/60',
    text: 'text-slate-300',
    border: 'border-slate-800',
  },
};

export const StatusBadge: React.FC<StatusBadgeProps> = ({
  label,
  variant = 'neutral',
  size = 'sm',
  icon,
  className = '',
}) => {
  const styles = variantStyles[variant];
  const sizeClasses = size === 'sm' ? 'px-2 py-0.5 text-xs' : 'px-2.5 py-1 text-sm';

  return (
    <span
      role="status"
      aria-label={`${variant} status: ${label}`}
      className={`inline-flex items-center gap-1.5 font-medium rounded border ${styles.bg} ${styles.text} ${styles.border} ${sizeClasses} ${className}`}
    >
      {icon && <span aria-hidden="true">{icon}</span>}
      <span className="truncate">{label}</span>
    </span>
  );
};
