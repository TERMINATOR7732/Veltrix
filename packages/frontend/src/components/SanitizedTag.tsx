import React from 'react';
import { sanitizeTagValue } from '../utils/formatters';

interface SanitizedTagProps {
  keyName: string;
  value: string;
  className?: string;
}

/**
 * SCN-P07-2-025: XSS-Safe Metadata Tag Renderer.
 * Ensures user-supplied tags (e.g. `<script>alert(1)</script>`) are strictly escaped.
 */
export const SanitizedTag: React.FC<SanitizedTagProps> = ({ keyName, value, className = '' }) => {
  const safeKey = sanitizeTagValue(keyName);
  const safeValue = sanitizeTagValue(value);

  return (
    <span
      data-testid="sanitized-tag"
      className={`inline-flex items-center gap-1 font-mono text-xs px-2 py-0.5 rounded bg-surface-sunken border border-border-subtle text-text-secondary ${className}`}
    >
      <span className="text-text-muted">{safeKey}:</span>
      <span className="text-text-primary font-medium">{safeValue}</span>
    </span>
  );
};
