import { describe, it, expect } from 'vitest';
import {
  formatMicros,
  formatCurrency,
  formatPercent,
  formatBytes,
  sanitizeTagValue,
} from '../utils/formatters';

describe('Formatters & Sanitization', () => {
  it('formats micro-USD to standard USD currency strings', () => {
    expect(formatMicros(140364400000, 'USD')).toBe('$140,364.40');
    expect(formatMicros(0, 'USD')).toBe('$0.00');
    expect(formatMicros(null)).toBe('—');
  });

  it('formats standard currency with tabular numerals', () => {
    expect(formatCurrency(480.0, 'USD')).toBe('$480.00');
    expect(formatCurrency(1250000.5, 'USD')).toBe('$1,250,000.50');
    expect(formatCurrency(undefined)).toBe('—');
  });

  it('formats percentages accurately', () => {
    expect(formatPercent(34.5)).toBe('34.5%');
    expect(formatPercent(100.0, 0)).toBe('100%');
  });

  it('formats byte metrics with binary units', () => {
    expect(formatBytes(104857600)).toBe('100.0 MB');
    expect(formatBytes(1073741824)).toBe('1.0 GB');
  });

  it('SCN-P07-2-025: strictly sanitizes dangerous HTML script payloads in user tags', () => {
    const rawTag = '<script>alert(1)</script>';
    const sanitized = sanitizeTagValue(rawTag);
    expect(sanitized).toBe('&lt;script&gt;alert(1)&lt;/script&gt;');
    expect(sanitized).not.toContain('<script>');
  });

  it('SCN-P07-2-025: sanitizes event handlers and quotes in tag strings', () => {
    const imgXss = '<img src=x onerror=alert(1)>';
    const sanitized = sanitizeTagValue(imgXss);
    expect(sanitized).toBe('&lt;img src=x onerror=alert(1)&gt;');
  });
});
