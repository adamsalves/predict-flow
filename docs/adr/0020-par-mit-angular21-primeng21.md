# ADR-0020: Par MIT Angular 21 + PrimeNG 21 para a biblioteca de UI

- Status: Aceito
- Data: 2026-12-10

## Contexto

O scaffold da #12 começou no par Angular 22 + PrimeNG 22 (versões latest no dia do
scaffold). A validação ao vivo do demo revelou um **toast de "Invalid PrimeUI
License"** no primeiro render: o PrimeNG 22 e o `@primeuix/themes` 3.x migraram para
a licença comercial PrimeUI (arquivos `LICENSE.md` das duas bibliotecas apontam
para <https://primeui.dev/licenses>), abandonando o MIT das gerações anteriores.

O projeto é open source (demo local, ADR-0010) e todo o restante do stack é
licença permissiva (Python/ML MIT/BSD/Apache; Angular MIT). Vender — mesmo que só
visualmente — a tela de demo com um toast de licença comercial inválida é um custo
de credibilidade direto; manter a geração 22 exigiria ou aceitar o toast, ou aderir
à "Community License" (chave de API) de um produto comercial.

Fatos medidos no momento da decisão:

- `primeng@21.1.6` existe e seu `LICENSE.md` traz **"PRIMENG COMMUNITY VERSIONS
  LICENSE — The MIT License (MIT)"**; as dependências `@primeuix/styled`,
  `@primeuix/styles`, `@primeuix/utils` e `@primeuix/motion` são MIT.
- `@primeuix/themes@2.0.3` (a geração que pareia com o PrimeNG 21) é **MIT**
  (`LICENSE` com "MIT License, Copyright (c) 2025 PrimeTek"); as versões 3.x
  carregam a licença PrimeUI.
- Angular 21 (`21.2.x`) está em runway de suporte até ~mai/2027, usa os mesmos
  builders (`@angular/build:application`, `@angular/build:unit-test`), mantém
  **zoneless por padrão** (sem `zone.js`), o runner de testes vitest (4.x) e o
  mesmo sistema de temas (`providePrimeNG` + `definePreset`).
- Probe local em `/tmp` provou o par 21: build 377,95 kB inicial, lint e testes
  verdes com a mesma integração (`provideAnimationsAsync` + `providePrimeNG` +
  preset por `definePreset(Aura, …)`).

## Decisão

- O par oficial da UI do predict-flow é **Angular 21.x + PrimeNG 21.x +
  `@primeuix/themes` 2.x** — todos MIT ("par MIT").
- Pin inicial: `@angular/*` `^21.2`, `@angular/build`/`cli` `21.2.32`,
  `primeng` `21.1.6`, `@primeuix/themes` `2.0.3`, `@angular-eslint` `21.4.0`,
  `typescript` `~5.9.2`, `vitest` `^4` (com `@vitest/coverage-v8` `^4.1.12`).
- O gate de licença entra na rotina de avaliação de dependências de UI: qualquer
  bump de major do PrimeNG/themes exige conferir o `LICENSE.md` antes do pin.

## Alternativas rejeitadas

- **Manter a geração 22 e aderir à Community License (chave)**: rejeitada — cliff
  comercial no M5 (a chave é necessária exatamente quando o produto sai da demo) e
  fricção de chave/registro para cada contribuidor que rodar o frontend.
- **Manter a geração 22 com o toast "Invalid PrimeUI License" na tela**: rejeitada
  — o demo é a vitrine do projeto; erro de licença em produção-local destrói
  credibilidade.
- **Angular Material em vez de PrimeNG**: rejeitada — rework desproporcional do
  scaffold e das issues de features (#20/#25/#13) por causa do licenciamento, sem
  ganho funcional equivalente na jornada (tabelas de fila, formulários, gauges).

## Consequências

- **Signal Forms** (estáveis na geração 22) não estão disponíveis na 21: os
  formulários da #20 usam **Reactive Forms** (estáveis e maduros em toda a geração
  14–22). O padrão continua "formulários no contrato OpenAPI estável" (ADR-0013).
- Runway de suporte do Angular 21 até ~mai/2027: a reavaliação do par (inclusive
  voltar a avaliar o licenciamento da PrimeTek) acontece na migração para o major
  seguinte, não antes.
- A toolchain de build da geração 21 carrega **17 vulnerabilidades moderate
  conhecidas** (cadeias `glob`/`minimatch`/`css-what` de `@angular/cli`,
  `@angular/build` e `angular-eslint` — todas em `devDependencies`, sem exposição
  runtime). A política do `npm audit --audit-level=high` as tolera; o custo fica
  registrado aqui e revisado nos bumps.
- `tar` (cadeia `@angular/cli → pacote → node-gyp`) tem advisory **high** fechado
  apenas em `8.0.2+`, fora do range declarado da geração 21: pin via `overrides`
  no `package.json` (`tar ^8.1.7`), a mesma técnica do bump deliberado do
  `typescript-eslint` registrado no README.
- Nenhuma estrutura de código muda: `features/core/` (ADR-0019), specs, preset de
  tema e proxy continuam idênticos — o re-pin da #12 tocou apenas versões.
