import { Component } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';

/**
 * Application shell: persistent demo banner (ADR-0010), main navigation and
 * the router outlet. Visual identity comes from the semantic tokens in
 * styles.css / app-preset.ts.
 */
@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App {}
