import React from 'react';
import { StatusBadge, BadgeVariant } from './StatusBadge';

interface MetricCardProps {
  title: string;
  value: string;
  comparison?: string;
  comparisonPositive?: boolean;
  badgeLabel?: string;
  badgeVariant?: BadgeVariant;
  footerContext?: string;
  className?: string;
}

export const MetricCard: React.FC<MetricCardProps> = ({
  title,
  value,
  comparison,
  comparisonPositive,
  badgeLabel,
  badgeVariant = 'neutral',
  footerContext,
  className = '',
}) => {
  return (
    <div
      className={`bg-surface border border-border-subtle rounded-md p-4 flex flex-col justify-between hover:border-border-strong transition-colors ${className}`}
    >
      <div className="flex items-center justify-between gap-2 mb-2">
        <span className="text-xs font-medium text-text-secondary uppercase tracking-wider">
          {title}
        </span>
        {badgeLabel && <StatusBadge label={badgeLabel} variant={badgeVariant} size="sm" />}
      </div>

      <div className="flex items-baseline justify-between gap-2 my-1">
        <span className="text-2xl font-semibold text-text-primary font-tabular tracking-tight">
          {value}
        </span>
        {comparison && (
          <span
            className={`text-xs font-medium font-tabular ${
              comparisonPositive === true
                ? 'text-emerald-400'
                : comparisonPositive === false
                ? 'text-rose-400'
                : 'text-text-secondary'
            }`}
          >
            {comparison}
          </span>
        )}
      </div>

      {footerContext && (
        <div className="mt-3 pt-2 border-t border-border-subtle text-xs text-text-muted truncate">
          {footerContext}
        </div>
      )}
    </div>
  );
};
