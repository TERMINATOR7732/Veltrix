/**
 * High-precision formatting and security sanitization utilities.
 */

/**
 * Formats micro-USD integer amounts (1 USD = 1,000,000 micros) into formatted currency.
 */
export function formatMicros(
  micros: number | string | undefined | null,
  currency = 'USD',
  fractionDigits = 2
): string {
  if (micros === undefined || micros === null || isNaN(Number(micros))) {
    return '—';
  }
  const numeric = typeof micros === 'string' ? parseFloat(micros) : micros;
  const standardUnits = numeric / 1_000_000;

  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(standardUnits);
}

/**
 * Formats standard floating currency numbers with tabular numeric support.
 */
export function formatCurrency(
  amount: number | undefined | null,
  currency = 'USD',
  fractionDigits = 2
): string {
  if (amount === undefined || amount === null || isNaN(amount)) {
    return '—';
  }
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency,
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(amount);
}

/**
 * Formats percentage with sign and fixed decimal places.
 */
export function formatPercent(value: number | undefined | null, decimals = 1): string {
  if (value === undefined || value === null || isNaN(value)) {
    return '—';
  }
  return `${value.toFixed(decimals)}%`;
}

/**
 * Formats byte counts into human-readable binary prefixes.
 */
export function formatBytes(bytes: number | undefined | null): string {
  if (!bytes || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(1024));
  return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
}

/**
 * Formats ISO timestamps into readable localized UTC/standard strings.
 */
export function formatIsoDate(isoString: string | undefined | null): string {
  if (!isoString) return '—';
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return isoString;
    return d.toLocaleDateString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });
  } catch {
    return isoString;
  }
}

/**
 * SCN-P07-2-025: Strict HTML Sanitizer for user-supplied tags and metadata strings.
 * Guarantees script injections like `<script>alert(1)</script>` cannot execute.
 */
export function sanitizeTagValue(raw: string | undefined | null): string {
  if (!raw) return '';
  return String(raw)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
