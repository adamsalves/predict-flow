import { Component } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import { DialogTrap } from './dialog-trap';

@Component({
  imports: [DialogTrap],
  template: `
    <button id="opener" type="button">abrir</button>
    <div id="trap-host" appDialogTrap (dialogClosed)="closes = closes + 1">
      <div id="shell" class="cd-dialog" role="dialog" aria-modal="true" tabindex="-1">
        <input id="field-a" />
        <button id="button-b" type="button">fechar</button>
      </div>
    </div>
  `,
})
class TrapHost {
  closes = 0;
}

/** A dialog with a shell but NO trap-able focusables: the wrap dispatches nothing. */
@Component({
  imports: [DialogTrap],
  template: `
    <div id="empty-host" appDialogTrap [trapFocusSelector]="'.empty-shell'">
      <div id="empty-shell" class="empty-shell" tabindex="-1"></div>
    </div>
  `,
})
class EmptyTrapHost {}

/** Creates the trap host AFTER the focus arrangement (capture is one-shot). */
function createTrapHost(): { fixture: ComponentFixture<TrapHost>; host: TrapHost } {
  TestBed.configureTestingModule({ imports: [TrapHost] });
  const fixture = TestBed.createComponent(TrapHost);
  fixture.detectChanges();
  return { fixture, host: fixture.componentInstance };
}

describe('DialogTrap (issue #25 A8, extracted from compare-dialog)', () => {
  function trapEvent(key: 'Tab' | 'Escape', shift = false): KeyboardEvent {
    const event = new KeyboardEvent('keydown', { key, shiftKey: shift, cancelable: true, bubbles: true });
    document.getElementById('trap-host')?.dispatchEvent(event);
    return event;
  }

  it('focuses the dialog shell on open after capturing the opener', () => {
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    try {
      opener.focus();
      const { fixture, host } = createTrapHost();
      expect(document.activeElement?.id).toBe('shell');
      expect(host.closes).toBe(0);
      fixture.destroy();
      // The opener held focus before the trap: it gets it back on close.
      expect(document.activeElement).toBe(opener);
    } finally {
      opener.remove();
    }
  });

  it('wraps Shift+Tab from the shell to the last focusable (trap)', () => {
    // Mutant M-trap-shift: removing the shift branch leaves the default in
    // place — no preventDefault and no jump to the last focusable.
    createTrapHost();
    const event = trapEvent('Tab', true);
    expect(event.defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe('button-b');
  });

  it('wraps Tab from the last focusable back to the first (trap)', () => {
    createTrapHost();
    (document.getElementById('button-b') as HTMLButtonElement).focus();
    // Mutant M-trap-forward: removing the forward branch lets Tab leave the
    // dialog (no preventDefault, no wrap to the input).
    const event = trapEvent('Tab');
    expect(event.defaultPrevented).toBe(true);
    expect(document.activeElement?.id).toBe('field-a');
  });

  it('lets plain Tab and non-wrapping Shift+Tab fall through untouched', () => {
    createTrapHost();
    // From the shell, plain Tab walks inside the dialog: browser default.
    expect(trapEvent('Tab').defaultPrevented).toBe(false);
    // From the LAST field (neither first nor shell), Shift+Tab walks back:
    // browser default again.
    (document.getElementById('button-b') as HTMLButtonElement).focus();
    expect(trapEvent('Tab', true).defaultPrevented).toBe(false);
  });

  it('closes on Escape', () => {
    const { fixture, host } = createTrapHost();
    trapEvent('Escape');
    expect(host.closes).toBe(1);
    fixture.destroy();
  });

  it('wraps Tab over a shell without trap-able focusables (no dispatch, nothing throws)', () => {
    TestBed.configureTestingModule({ imports: [EmptyTrapHost] });
    const empty = TestBed.createComponent(EmptyTrapHost);
    if (document.activeElement instanceof HTMLElement) {
      document.activeElement.blur();
    }
    empty.detectChanges();
    // The shell (the trapFocusSelector target) EXISTS and takes focus on
    // open; the empty part is the FOCUSABLE list: the wrap prevents the
    // default but dispatches nowhere (last is undefined) — nothing throws.
    const event = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, cancelable: true, bubbles: true });
    document.getElementById('empty-host')?.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    empty.destroy();
  });
});
