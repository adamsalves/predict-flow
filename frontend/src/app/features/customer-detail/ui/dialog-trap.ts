import {
  Directive,
  ElementRef,
  OnDestroy,
  AfterViewInit,
  inject,
  input,
  output,
} from '@angular/core';

/**
 * Focus trap of the feature's modal dialogs (issue #25, A8): one directive
 * reused by the epoch-comparison dialog (PR 1) and the action dialog (PR 2).
 *
 * Placed on the overlay element, it captures the opener at open time, moves
 * focus into the dialog shell (the keyboard entry point), wraps Tab and
 * Shift+Tab inside the dialog (WCAG 2.1.2) and closes on Escape. On destroy
 * focus returns to the opener. Angular matches key bindings exactly, so
 * Shift+Tab never fires the bare Tab binding.
 */
@Directive({
  selector: '[appDialogTrap]',
  host: {
    '(keydown.tab)': 'trapTab($event)',
    '(keydown.shift.tab)': 'trapTab($event)',
    '(keydown.escape)': 'onEscape()',
  },
})
export class DialogTrap implements AfterViewInit, OnDestroy {
  /** Emits when the user dismisses the dialog with Escape. */
  readonly dialogClosed = output<void>();

  /**
   * Selector of the dialog shell inside the overlay: the element that takes
   * focus on open (it carries `tabindex="-1"`, `role="dialog"`).
   */
  readonly trapFocusSelector = input<string>('.cd-dialog');

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  /** The element focus returns to when the dialog closes (the opener). */
  private restoreTo: HTMLElement | null = null;

  ngAfterViewInit(): void {
    const active = document.activeElement;
    this.restoreTo = active instanceof HTMLElement ? active : null;
    this.host.nativeElement.querySelector<HTMLElement>(this.trapFocusSelector())?.focus();
  }

  ngOnDestroy(): void {
    // Focusing a detached element is a no-op per the HTML spec: if the
    // whole page already left the DOM there is nothing worth restoring.
    this.restoreTo?.focus();
  }

  /** Escape dismisses: the host closes the dialog (removing it from the DOM). */
  onEscape(): void {
    this.dialogClosed.emit();
  }

  /**
   * Keyboard trap (WCAG 2.1.2): Tab and Shift+Tab wrap inside the dialog
   * instead of escaping to the page behind the overlay. Keydown events of
   * the inner focusables bubble up to the overlay host.
   */
  trapTab(event: KeyboardEvent): void {
    const focusables = Array.from(
      this.host.nativeElement.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    const shell = this.host.nativeElement.querySelector<HTMLElement>(this.trapFocusSelector());
    if (event.shiftKey && (active === first || active === shell)) {
      event.preventDefault();
      last?.focus();
      return;
    }
    if (!event.shiftKey && active === last) {
      event.preventDefault();
      // active === last implies a non-empty focusable list: first exists.
      first.focus();
    }
  }
}
