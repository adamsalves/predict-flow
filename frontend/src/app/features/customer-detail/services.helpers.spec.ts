import { describe, expect, it } from 'vitest';

import {
  attributeEntries,
  attributeText,
  highlightParts,
  matchesFilter,
  matchesSearch,
  visibleCount,
  visibleEntries,
} from './services.helpers';

const entries = attributeEntries({
  gender: 'Female',
  tenure: 9,
  MonthlyCharges: 59.9,
  Partner: null,
});

describe('attributeEntries', () => {
  it('maps the snapshot attributes to labeled rows with kind detection', () => {
    expect(entries.map((entry) => entry.label)).toEqual([
      'Gênero',
      'Tempo de casa',
      'Mensalidade',
      'Parceiro(a)',
    ]);
    expect(entries.map((entry) => entry.isNumber)).toEqual([false, true, true, false]);
  });

  it('keeps unknown features raw', () => {
    const unknown = attributeEntries({ future_attr: 'x' });
    expect(unknown[0].label).toBe('future_attr');
  });
});

describe('matchesFilter', () => {
  it('filters numbers, categoricals and everything', () => {
    expect(entries.filter((entry) => matchesFilter(entry, 'num')).map((e) => e.key)).toEqual([
      'tenure',
      'MonthlyCharges',
    ]);
    expect(entries.filter((entry) => matchesFilter(entry, 'text')).map((e) => e.key)).toEqual([
      'gender',
      'Partner',
    ]);
    expect(entries.filter((entry) => matchesFilter(entry, 'all'))).toHaveLength(4);
  });
});

describe('matchesSearch', () => {
  it('matches label, raw key and value case-insensitively', () => {
    expect(matchesSearch(entries[0], 'gênero')).toBe(true);
    expect(matchesSearch(entries[0], 'gender')).toBe(true);
    expect(matchesSearch(entries[0], 'female')).toBe(true);
    expect(matchesSearch(entries[1], '9')).toBe(true);
    expect(matchesSearch(entries[1], 'tempo')).toBe(true);
  });

  it('treats empty and whitespace queries as match-all', () => {
    expect(matchesSearch(entries[0], '')).toBe(true);
    expect(matchesSearch(entries[0], '   ')).toBe(true);
  });

  it('does not match the null value text', () => {
    expect(matchesSearch(entries[3], 'null')).toBe(false);
    expect(matchesSearch(entries[3], 'parceiro')).toBe(true);
  });

  it('rejects non-matching terms', () => {
    expect(matchesSearch(entries[0], 'phone')).toBe(false);
  });
});

describe('visibleEntries + visibleCount', () => {
  it('applies the kind filter and the search together', () => {
    const visible = visibleEntries(entries, 'num', '59');
    expect(visible.map((entry) => entry.key)).toEqual(['MonthlyCharges']);
    expect(visibleCount(entries, 'all', '')).toBe(4);
    expect(visibleCount(entries, 'text', 'zzz')).toBe(0);
  });
});

describe('highlightParts', () => {
  it('returns one unhighlighted piece for empty queries', () => {
    expect(highlightParts('Female', '')).toEqual([{ text: 'Female', hit: false }]);
  });

  it('returns one unhighlighted piece when there is no match', () => {
    expect(highlightParts('Female', 'zzz')).toEqual([{ text: 'Female', hit: false }]);
  });

  it('splits every hit case-insensitively (value has two)', () => {
    const parts = highlightParts('Month-to-month', 'MONTH');
    expect(parts).toEqual([
      { text: 'Month', hit: true },
      { text: '-to-', hit: false },
      { text: 'month', hit: true },
    ]);
  });

  it('splits multiple hits across the value', () => {
    const parts = highlightParts('abab', 'ab');
    expect(parts).toEqual([
      { text: 'ab', hit: true },
      { text: 'ab', hit: true },
    ]);
  });

  it('renders numbers and the null dash', () => {
    expect(highlightParts(59.9, '59')).toEqual([
      { text: '59', hit: true },
      { text: '.9', hit: false },
    ]);
    expect(highlightParts(null, 'x')).toEqual([{ text: '—', hit: false }]);
  });
});

describe('attributeText', () => {
  it('formats numbers and passes strings through', () => {
    expect(attributeText(1074)).toBe('1.074');
    expect(attributeText('Mailed check')).toBe('Mailed check');
    expect(attributeText(null)).toBe('—');
  });
});
