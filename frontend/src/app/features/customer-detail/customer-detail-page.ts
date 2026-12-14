import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  Injector,
  OnDestroy,
  afterNextRender,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { Location } from '@angular/common';
import { ActivatedRoute, RouterLink } from '@angular/router';

import { formatDate } from './format';
import { ActionsSection } from './sections/actions-section';
import { CurrentPredictionsSection } from './sections/current-predictions-section';
import { ServicesSection } from './sections/services-section';
import { TimelineSection } from './sections/timeline-section';
import { CustomerDetailStore } from './customer-detail.store';
import { REDUCED_MOTION } from './ui/count-up';

/** One chip of the section navigation (scrollspy). */
interface NavSection {
  id: string;
  label: string;
}

/**
 * The customer 360 page (issue #25): deep link by `customer_id_ext` loads
 * the detail through the signal store (loading skeleton, honest error with
 * request_id + retry, ready renders the five sections). The sticky section
 * nav scrolls with the ratified order and the IntersectionObserver
 * scrollspy highlights the section in view; "← Voltar à fila" is
 * `location.back()` with the Fila crumb as the fallback route link (D5).
 */
@Component({
  selector: 'app-customer-detail-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [RouterLink, ServicesSection, CurrentPredictionsSection, TimelineSection, ActionsSection],
  templateUrl: './customer-detail-page.html',
  styleUrl: './customer-detail-page.css',
})
export class CustomerDetailPage implements OnDestroy {
  protected readonly store = inject(CustomerDetailStore);
  private readonly route = inject(ActivatedRoute);
  private readonly location = inject(Location);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly reduced = inject(REDUCED_MOTION);
  private readonly injector = inject(Injector);

  protected readonly fmt = { date: formatDate };
  protected readonly activeSection = signal<string | null>(null);
  private observer: IntersectionObserver | null = null;

  constructor() {
    this.route.paramMap
      .pipe(takeUntilDestroyed())
      .subscribe((params) => {
        const customerIdExt = params.get('customer_id_ext');
        if (customerIdExt !== null) {
          this.store.load(customerIdExt);
        }
      });
    // The scrollspy registers only when the spy sections actually exist in
    // the DOM. Registering at view init watched the loading skeleton alone
    // (no section renders yet) and the chip highlight never lit up in the
    // real loading → ready flow. The phase effect re-registers on every
    // detail that reaches the ready state (A1 review finding).
    effect(() => {
      if (this.store.state().phase !== 'ready') {
        return;
      }
      // The effect callback is not an injection context: the explicit
      // injector attaches the one-shot render hook to this component.
      afterNextRender(
        () => this.observeSpySections(),
        { injector: this.injector },
      );
    });
  }

  /** Section chips: the timeline chip only when the history exists. */
  protected readonly navSections = computed<NavSection[]>(() => {
    const state = this.store.state();
    const sections: NavSection[] = [
      { id: 'sec-perfil', label: 'Perfil' },
      { id: 'sec-servicos', label: 'Serviços' },
      { id: 'sec-preds', label: 'Predições vigentes' },
    ];
    if (state.phase === 'ready' && state.detail.timeline_total > 0) {
      sections.push({ id: 'sec-timeline', label: 'Linha do tempo' });
    }
    sections.push({ id: 'sec-acoes', label: 'Ações' });
    return sections;
  });
  /** Registers the observer over the spy sections that exist right now. */
  private observeSpySections(): void {
    if (typeof IntersectionObserver === 'undefined') {
      return;
    }
    this.observer?.disconnect();
    this.observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            this.activeSection.set(entry.target.id);
          }
        }
      },
      { rootMargin: '-96px 0px -40% 0px' },
    );
    for (const section of this.host.nativeElement.querySelectorAll('[data-spy-section]')) {
      this.observer.observe(section);
    }
  }

  ngOnDestroy(): void {
    this.observer?.disconnect();
  }

  /** Section navigation: scrolls (honoring reduced motion) and moves focus. */
  scrollToSection(id: string): void {
    const target = document.getElementById(id);
    if (target === null) {
      return;
    }
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'start', behavior: this.reduced ? 'auto' : 'smooth' });
    }
    target.focus();
  }

  /** D5: history back; the Fila crumb is the fallback route link. */
  goBack(): void {
    this.location.back();
  }
}
