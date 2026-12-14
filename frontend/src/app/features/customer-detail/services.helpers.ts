import type { components } from '../../../types/api-schema';

import { formatValue } from './format';
import { featureLabel } from './labels';

type CustomerServiceSnapshot = components['schemas']['CustomerServiceSnapshot'];

/** Attribute kind filter of the services grid (issue #25). */
export type AttributeKindFilter = 'all' | 'num' | 'text';

/** One attribute row of the services grid. */
export interface AttributeEntry {
  key: string;
  /** pt-BR label; unknown features fall back to the raw name. */
  label: string;
  value: string | number | null;
  isNumber: boolean;
}

/** Flattens one snapshot's attributes into ordered grid rows. */
export function attributeEntries(
  attributes: CustomerServiceSnapshot['attributes'],
): AttributeEntry[] {
  return Object.entries(attributes).map(([key, value]) => ({
    key,
    label: featureLabel(key),
    value,
    isNumber: typeof value === 'number',
  }));
}

/** Kind filter: numbers, categoricals or everything. */
export function matchesFilter(entry: AttributeEntry, filter: AttributeKindFilter): boolean {
  if (filter === 'num') {
    return entry.isNumber;
  }
  if (filter === 'text') {
    return !entry.isNumber;
  }
  return true;
}

/**
 * Case-insensitive search over label + raw key + DISPLAYED value (empty
 * query matches all). The haystack uses the same text the grid renders, so
 * the analyst searches what they see.
 */
export function matchesSearch(entry: AttributeEntry, query: string): boolean {
  const term = query.trim().toLowerCase();
  if (term === '') {
    return true;
  }
  const haystack =
    `${entry.label} ${entry.key} ${entry.value === null ? '' : attributeText(entry.value)}`.toLowerCase();
  return haystack.includes(term);
}

/** Rows that survive both the kind filter and the search term. */
export function visibleEntries(
  entries: AttributeEntry[],
  filter: AttributeKindFilter,
  query: string,
): AttributeEntry[] {
  return entries.filter((entry) => matchesFilter(entry, filter) && matchesSearch(entry, query));
}

/** One piece of the search-highlighted value text. */
export interface HighlightPart {
  text: string;
  hit: boolean;
}

/**
 * Splits a value into hit/non-hit pieces for the <mark> highlight — no
 * innerHTML: the parts render as plain text nodes, so a hostile attribute
 * value can never inject markup.
 */
export function highlightParts(value: string | number | null, query: string): HighlightPart[] {
  const raw = value === null ? '—' : String(value);
  const term = query.trim().toLowerCase();
  if (term === '') {
    return [{ text: raw, hit: false }];
  }
  const lower = raw.toLowerCase();
  if (!lower.includes(term)) {
    return [{ text: raw, hit: false }];
  }
  const parts: HighlightPart[] = [];
  let cursor = 0;
  let index = lower.indexOf(term);
  while (index !== -1) {
    if (index > cursor) {
      parts.push({ text: raw.slice(cursor, index), hit: false });
    }
    parts.push({ text: raw.slice(index, index + term.length), hit: true });
    cursor = index + term.length;
    index = lower.indexOf(term, cursor);
  }
  if (cursor < raw.length) {
    parts.push({ text: raw.slice(cursor), hit: false });
  }
  return parts;
}

/** The counter of the visible grid (`X de N atributos`). */
export function visibleCount(entries: AttributeEntry[], filter: AttributeKindFilter, query: string): number {
  return visibleEntries(entries, filter, query).length;
}

/** The displayed text of an attribute value (em dash for null). */
export function attributeText(value: string | number | null): string {
  return formatValue(value);
}
