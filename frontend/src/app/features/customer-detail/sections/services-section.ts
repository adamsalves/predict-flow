import { ChangeDetectionStrategy, Component, input, signal } from '@angular/core';

import type { components } from '../../../../types/api-schema';
import { formatDate } from '../format';
import { ORIGIN_LABEL } from '../labels';
import { UiBadge } from '../ui/badge';
import {
  attributeEntries,
  AttributeKindFilter,
  attributeText,
  highlightParts,
  visibleEntries,
} from '../services.helpers';

type CustomerServiceSnapshot = components['schemas']['CustomerServiceSnapshot'];

/**
 * Services section of the 360 view (issue #25): one card per current
 * snapshot with its provenance badge and validity, the 19 contract
 * attributes as a searchable/filterable grid with the honest counter, and
 * the per-customer empty state. Search highlights render as plain text
 * pieces (services.helpers), never as HTML.
 */
@Component({
  selector: 'app-services-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UiBadge],
  templateUrl: './services-section.html',
  styleUrl: './services-section.css',
})
export class ServicesSection {
  /** The customer's current service snapshots (possibly empty). */
  readonly services = input.required<CustomerServiceSnapshot[]>();

  protected readonly filter = signal<AttributeKindFilter>('all');
  protected readonly query = signal('');
  protected readonly fmt = { date: formatDate };

  protected setFilter(filter: AttributeKindFilter): void {
    this.filter.set(filter);
  }

  protected onSearch(value: string): void {
    this.query.set(value);
  }

  protected originLabel(origin: CustomerServiceSnapshot['data_origin']): { label: string; tone: string } {
    return ORIGIN_LABEL[origin];
  }

  protected entriesOf(snapshot: CustomerServiceSnapshot) {
    return attributeEntries(snapshot.attributes);
  }

  protected visibleOf(snapshot: CustomerServiceSnapshot) {
    return visibleEntries(attributeEntries(snapshot.attributes), this.filter(), this.query());
  }

  protected highlightOf(value: string | number | null, query: string) {
    // The highlight operates on the DISPLAYED text (formatted numbers), the
    // same text the search haystack uses.
    return highlightParts(attributeText(value), query);
  }
}
