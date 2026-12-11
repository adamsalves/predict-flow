# Frontend predict-flow-ui

Workspace Angular 21 (standalone, zoneless, signals) com PrimeNG 21 — o par MIT
da UI (licenciamento registrado na [ADR-0020](../docs/adr/0020-par-mit-angular21-primeng21.md)).
Este README é intencionalmente curto: a fonte da verdade é o [README da
raiz](../README.md) (quick start, portas, gates e convenções).

## Comandos

```bash
npm ci                      # instala as deps exatas do lockfile
npm run lint                # ESLint (@angular-eslint, inclui a11y de template)
npm run build               # build de produção (dist/, budgets no angular.json)
npm test -- --watch=false   # vitest com cobertura; gate no angular.json
```

- `ng serve` (npm start) usa `proxy.conf.json`: proxy `/api` → `http://127.0.0.1:8000`,
  mesma origem no dev — sem CORS no browser.
- `src/types/api-schema.ts` é **gerado** do contrato OpenAPI (codegen via
  `openapi-typescript`, ADR-0007) — nunca editar à mão; regenerar com
  `bash scripts/update_openapi_types.sh` da raiz. Política de compatibilidade e
  gates: seção "Contrato OpenAPI → types TypeScript" do [README da raiz](../README.md).
- `consumer-tests/` é o **consumer suite** da jornada (vitest standalone fora do
  `src/`, `*.consumer.ts`): specs que rodam predict → worklist → customers →
  actions → outcome via HTTP real contra um uvicorn vivo (ADR-0019), com seed
  único por run e asserts de presença sobre os types gerados. Rodar via script
  da raiz (sobe/mata o servidor por PID):

  ```bash
  DATABASE_URL=... MODEL_PATH="$PWD/models" MODEL_VERSION=v1 \
    bash scripts/run_consumer_tests.sh   # da raiz do repo
  ```

  O que cobrem, mutantes e CI: seção "Consumer tests da jornada" do
  [README da raiz](../README.md).
- E2E ainda não existe no repo (planejado na issue #41).
- Estrutura por features e contrato de estados da base: `src/app/core/README.md`
  e ADR-0019.
