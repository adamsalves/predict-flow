/**
 * pt-BR formatters of the customer 360 view (issue #25 D8). Numbers come
 * from the API payload and are never recomputed here — formatting is the
 * only transformation. UI text is pt-BR; code is English (AGENTS.md).
 */

/** Percentage with exactly one pt-BR decimal (`0.3714` → `37,1%`). */
export function formatPct(value: number): string {
  return `${((value * 100).toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 }))}%`;
}

/** Signed contribution with two pt-BR decimals (`+1,21` / `-0,50`). */
export function formatContrib(value: number): string {
  return value.toLocaleString('pt-BR', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
    signDisplay: 'always',
  });
}

/** Integer-ish pt-BR number (`1074` → `1.074`). */
export function formatNumber(value: number): string {
  return value.toLocaleString('pt-BR');
}

/** Factor value renderer: numbers format, strings pass through, `null` reads `—`. */
export function formatValue(value: string | number | null): string {
  if (value === null) {
    return '—';
  }
  if (typeof value === 'number') {
    return formatNumber(value);
  }
  return value;
}

/** Short pt-BR date (`30/11/2026`); `null` renders the em dash. */
export function formatDate(iso: string | null): string {
  if (iso === null) {
    return '—';
  }
  return new Date(iso).toLocaleDateString('pt-BR', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  });
}

/** Short pt-BR date-time (`30/11/2026 14:23`); `null` renders the em dash. */
export function formatDateTime(iso: string | null): string {
  if (iso === null) {
    return '—';
  }
  const date = new Date(iso);
  const day = formatDate(iso);
  const time = date.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
  return `${day} ${time}`;
}

/**
 * `estimated_cost` is TEXT on the contract (Decimal → string, D6): rendered
 * as-is with no reformatting or arithmetic; `null`/empty render the em dash.
 */
export function formatCost(cost: string | null): string {
  if (cost === null || cost === '') {
    return '—';
  }
  return cost;
}
