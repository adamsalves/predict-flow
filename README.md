# predict-flow

Predição de churn e suporte a decisões de retenção, com explicabilidade e avaliação disciplinada.

> **⚠️ Estado atual: demo local de desenvolvimento.** Este ambiente é single-tenant, roda apenas com dados públicos ou sintéticos e **não está pronto para dados reais de clientes** (ver [ADR-0010](docs/adr/0010-demo-versus-piloto.md)). Dados reais exigem o gate de piloto (#17).

## Limites da evidência — leia antes de qualquer número

- O dataset Telco sustenta **classificação histórica sem horizonte prospectivo observado**. Não se apresenta "churn em 90 dias" nem eficácia de retenção a partir dele (ver [ADR-0009](docs/adr/0009-target-temporalidade-e-avaliacao.md)).
- Simulação (`demo_backfill`), replay histórico (`historical_test`) e dados prospectivos são origens **separadas**, com KPIs que não se misturam ([ADR-0006](docs/adr/0006-feedback-e-origem-dos-dados.md)).
- SHAP é explicação preditiva, **não causal**. Nenhuma métrica de ação é apresentada como ROI ou retenção incremental sem desenho de comparação adequado, preferencialmente randomizado ([ADR-0011](docs/adr/0011-politica-de-decisao-e-acoes.md)).
- Nenhuma métrica ou meta é publicada neste README sem metodologia e origem registradas.

## Visão geral

O eixo do MVP: `importar → pontuar → priorizar → abrir cliente → decidir/registrar ação → observar outcome → avaliar`. O formulário de inferência é apenas sandbox.

As decisões arquiteturais e científicas estão registradas em [`docs/adr/`](docs/adr/README.md) — fonte da verdade do projeto (19 ADRs; a ADR-0004 é parcialmente superada pela ADR-0018).

## Pré-requisitos

- Docker com Docker Compose (v2)
- Python 3.12+ (para treinar o modelo antes do primeiro boot)
- `curl` (para os health checks do quickstart)

## Quickstart

```bash
git clone https://github.com/adamsalves/predict-flow.git
cd predict-flow
```

O backend **só sobe com um modelo publicado e verificado** (ADR-0003/ADR-0017): treine uma vez e faça o staging explícito dos artefatos para o volume de serving:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements-dev.txt -r backend/requirements-train.txt
python -m training.train   # treina e publica models/v1 + publication_registry.json

mkdir -p ml-artifacts
cp -r models/v1 ml-artifacts/
cp models/publication_registry.json ml-artifacts/
```

Suba o ambiente:

```bash
docker compose up --build -d
```

Aguarde o backend ficar pronto (o primeiro boot leva alguns segundos) e verifique os health checks e o modelo ativo:

```bash
until curl -sf http://127.0.0.1:8000/api/v1/health/live; do sleep 2; done  # interrompa com Ctrl+C se passar de ~1 min

curl http://127.0.0.1:8000/api/v1/health/live    # sempre 200
curl http://127.0.0.1:8000/api/v1/health/ready   # 200 com Postgres, 503 sem
curl http://127.0.0.1:8000/api/v1/model/info     # versão, digests, contrato e métricas do modelo ativo
```

Se o artefato, o manifesto ou o registro confiável estiverem ausentes ou adulterados, o backend **aborta o startup** com erro claro em vez de servir sem modelo verificado (`docker compose logs backend` mostra o motivo).

Para parar e remover os containers (o volume de dados do Postgres persiste):

```bash
docker compose down
```

Credenciais e portas são defaults de desenvolvimento local apenas (`127.0.0.1`), conforme ADR-0010. Para sobrescrevê-las, use variáveis de ambiente (`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`) ou um `backend/.env` (ignorado pelo git).

## Frontend (Angular + PrimeNG, a partir da #12)

O app da demo é um Angular standalone (zoneless, vitest, ADR-0019) com PrimeNG, servido pelo compose na porta **8081** (a 8080 é reservada de outra máquina; loopback-only, ADR-0010):

```bash
docker compose up --build -d
curl -sf http://127.0.0.1:8081            # 200, shell servido (lang="pt-BR"); o banner "Dados de demonstração" renderiza após o bootstrap (é client-rendered, sem SSR)
curl -sf http://127.0.0.1:8081/api/v1/health/live   # 200 VIA PROXY: mesma origem do nginx
```

Para desenvolvimento iterativo, o dev server roda com o mesmo esquema de mesma origem (`proxy.conf.json` faz o proxy `/api` → `127.0.0.1:8000` — sem CORS no browser em nenhum dos caminhos):

```bash
cd frontend
npm ci
npm start        # ng serve em http://localhost:4200, com proxy /api
```

Qualidade do frontend (o job `frontend` da CI roda a mesma sequência; gates com Node usam o CLI local `./node_modules/.bin/ng`, não `npx`):

```bash
npm run lint                  # ESLint + regras de acessibilidade de template (WCAG 2.2 AA)
npm run build                 # typecheck + budgets (500 kB warn / 1 MB error)
npm test -- --watch=false     # vitest; gate de cobertura fixado no angular.json (baseline 100%)
npm audit --audit-level=high  # política: high/critical falham, moderates tolerados
```

A política do `npm audit` está no 1º dia: vulnerabilidades **high/critical** falham o gate; **moderates são tolerados** e corrigidos em bumps deliberados (ex.: `typescript-eslint` 8.75.0 fechou a cadeia `minimatch` na fonte; o advisory high do `tar` na cadeia do CLI 21 fecha via `overrides`). Requisito de Node: ver `frontend/.nvmrc` (24.22.3).

A stack de UI é o **par MIT Angular 21 + PrimeNG 21** ([ADR-0020](docs/adr/0020-par-mit-angular21-primeng21.md)): o PrimeNG 22 migrou para licença comercial PrimeUI (o demo mostrava o toast "Invalid PrimeUI License"); a geração 21 é MIT e a decisão volta a ser avaliada no próximo major.

Contrato de estados da base (ADR-0008/0019): **erro** é normalizado na base (`ApiError` — envelope parseado estruturalmente, sem DTO manual) e **respostas obsoletas** são descartadas pelo operador do core; **loading/vazio** são convenção na base, com os componentes de apresentação chegando com as primeiras telas (#20/#25/#13). Detalhes em `frontend/src/app/core/README.md`.

## Contrato OpenAPI → types TypeScript (codegen, ADR-0007)

O contrato da API é exportado do app FastAPI para `frontend/openapi.json` e os types que o frontend consome são gerados dele (`frontend/src/types/api-schema.ts` via `openapi-typescript` 7.13.0, types-only). **Nenhum dos dois é editado à mão** — regeneração num comando único:

```bash
bash scripts/update_openapi_types.sh   # exporta a dump + roda o codegen (mesmo PR da mudança)
```

Cinco gates travam a cadeia (CI e `scripts/check_gates.sh` local):

| Gate | Onde | O que pega |
|---|---|---|
| `scripts/check_openapi_dump.sh` | job `backend` | dump commitada ≠ export vivo do FastAPI (byte a byte) |
| `scripts/check_openapi_codegen.sh` | job `frontend` | types commitados ≠ codegen sobre a dump (byte a byte) |
| oasdiff 1.42.0 (`breaking --fail-on MISSING-VERSION-BUMP`) | job `backend` | mudança **quebrante** do contrato sem bump deliberado de `API_VERSION` |
| `backend/tests/test_openapi_dump_contract.py` | job `backend` | dump ≠ contratos documentados (features, envelope de erro, pages, `risk_band`) |
| `scripts/check_frontend_strict.sh` | job `frontend` | `strict: true` ausente do tsconfig (null-safety dos types gerados) |

O oasdiff compara a dump do PR contra a dump da **main** (`git show origin/main:...`); enquanto a dump não existir na main (primeiro PR), a base é um documento vazio e tudo é aditivo por definição.

**Política de compatibilidade**: mudança **aditiva** = regen (`scripts/update_openapi_types.sh`) no MESMO PR — os gates de byte-diff pegam o esquecimento; mudança **quebrante** = o oasdiff falha a CI e só passa com **bump deliberado de MAJOR em `API_VERSION`** (ex.: 1.0.0 → 2.0.0) em `backend/app/main.py` no mesmo PR (escape hatch da ADR-0007; o `MISSING-VERSION-BUMP` do oasdiff exige aumento de major a partir de 1.0.0).

Paridade do contrato de features, de ponta a ponta — qualquer elo quebrado falha um gate específico: `model_meta.json` do modelo publicado ↔ `ModelLoader` (verificação no startup, ADR-0017) ↔ `backend/app/schemas/features.py` ↔ `PredictRequest` (pydantic) ↔ dump OpenAPI ↔ types TypeScript. Os dois primeiros elos são travados por `test_feature_contract_parity.py` e pelos checks do `load_active_model`; os três últimos pelo teste de contrato da dump.

Nota: o arquivo de types passa por um post-processamento determinístico (`scripts/postprocess_api_types.py`) — o codegen 7.13.0 emite o schema recursivo `JsonValue` (payloads de auditoria `dict[str, JsonValue]`) com auto-referência via indexed access, que o TypeScript rejeita (TS2502); o script reescreve via indireção de interface e falha fechada se a forma do output do codegen mudar.

### Consumer tests da jornada (HTTP real, ADR-0019)

Além dos gates de dump/types, a suíte `frontend/consumer-tests/` consome o contrato de verdade: specs vitest standalone (FORA do `src/`, `*.consumer.ts` — o builder do Angular não os descobre) que rodam a jornada — predict → worklist → customers → actions → outcome — via **HTTP real** contra um uvicorn vivo (Postgres acessível e modelo publicado; `fetch` nativo do Node, sem mocks). Cada spec semeia a própria predição (chave de idempotência e `customer_id_ext` únicos por run, então a suíte é re-executável em banco suja) e asserta **presença de campos**, nunca só status — a verdade estrutural dos types gerados é verificada, não assumida; os specs nomeiam os mutantes de backend que derrubam (M1–M8).

```bash
DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  MODEL_PATH="$PWD/models" MODEL_VERSION=v1 \
  bash scripts/run_consumer_tests.sh
```

O script valida o ambiente, sobe o uvicorn em `CONSUMER_API_PORT` (default 8001), espera `/api/v1/health/live`, roda `tsc -p consumer-tests` (gate de tipo: divergência de contrato no payload tipado é erro de compilação) e o vitest, e mata o servidor pelo PID. Os 7 specs cobrem predict (201 + replay 200 deep-equal + 422 sem chave), worklist (página e colunas de exposição), customers (lista e detail 360 com timeline), actions (create planned + PATCH executado com versão incrementada), outcome (409 de janela imatura — o lado maduro fica nos testes de serviço), model-info e errors (envelope com request_id em 404/422). No CI rodam no fim do job `backend` (após o smoke do loader, com o artefato `ci-smoke` publicado em `/tmp/pf-models`).

## Banco de dados (migrações)

O schema de domínio (clientes, serviços e predições — ADR-0005/0006/0015) é versionado com Alembic em `backend/alembic/`. Com o ambiente do Quickstart de pé, aplique as migrações dentro do container:

```bash
docker compose exec backend alembic upgrade head
```

Localmente (venv ativa, Postgres acessível em `DATABASE_URL`):

```bash
cd backend
alembic upgrade head     # aplica as migrações pendentes
alembic downgrade base   # desfaz tudo (comportamento definido e testado)
```

A URL de conexão vem sempre da configuração da aplicação (`DATABASE_URL`) — nunca é fixada no `alembic.ini`. A suíte de testes cria bancos temporários no Postgres real, aplica a migração neles e valida constraints, índices e concorrência contra o banco (sem mocks do ORM); sem Postgres, esses testes se auto-pulam.

## Convenções transversais da API

Estabelecidas na issue #40 (ADR-0007/0012/0014), valem para todo endpoint de domínio — nenhum router reimplementa estas peças:

- **Envelope de erro único**: validação (422), domínio (400), concorrência otimista (409), HTTP e falha inesperada (500) saem no mesmo formato — `{"error": {"code", "message", "request_id", "details?"}}` — documentado no OpenAPI. A resposta nunca carrega payload, features, segredos ou stack trace; detalhes de validação omitem o valor de entrada (PII).
- **`X-Request-ID`**: gerado (UUID) ou propagado quando seguro (curto, charset log-safe); a resposta e a linha de log compartilham o mesmo id.
- **Logs JSON de acesso**: uma linha por request com método, rota (template com parâmetros mascarados — nunca o path cru, que pode conter PII), status e latência. Payloads, headers e query strings nunca são logados.
- **Sessão por request** (ADR-0012): a dependency `get_session` cria uma sessão por request/operação e sempre a fecha; services delimitam transações e o fechamento sem commit reverte o trabalho pendente.
- **Paginação**: `limit` (1–100, default 20) e `offset` via dependency `page_params`; `paginate` aplica ordenação estável com desempate único (chave primária) e retorna o total. Páginas não repetem nem omitem linhas sob escritas concorrentes.
- **Readiness limitada**: `/health/ready` sonda o banco com `connect_timeout` + `statement_timeout` derivados de `DB_READINESS_TIMEOUT_SECONDS` (default 2s) — banco lento ou inalcançável retorna 503 no envelope em tempo limitado.

## Predição: `POST /api/v1/predict` (issue #9)

Inferência síncrona persistida, com auditoria mínima e retry seguro:

- **Request estático** com as 19 features do contrato (tipos validados estritamente — string onde o contrato diz `int` é 422, não coerção silenciosa; ADR-0013) + `customer_id_ext` opcional — ausente marca sandbox anônima, que nunca entra na projeção vigente nem na worklist (`GET /api/v1/worklist`).
- **`Idempotency-Key` obrigatório** (ADR-0014): mesma chave com payload equivalente → **200** com o resultado gravado, sem duplicar; mesma chave com payload diferente → **409**; nova predição intencional usa chave nova e preserva o histórico (append-only).
- **Resposta 201** com probabilidade, `risk_level` provisório (threshold versionado do manifesto), explicação no DTO estável com método/unidade (ADR-0018), `model_version`, `score_at` e a limitação do target. Scores da demo são **históricos/simulados** — nunca "churn em N dias" (ADR-0009); `feature_as_of` permanece ausente de forma explícita.
- **Janela de outcome simulada** (issue #10): toda predição `prospective` nasce com `outcome_window_start = score_at` e `outcome_window_end = score_at + OUTCOME_WINDOW_DAYS` (default 90, `gt=0`) — janela carimbada pelo servidor, nunca aceita do cliente; um `actual_churn=false` prospectivo só é gravado após a maturidade completa da janela (CHECK do banco, ADR-0005). Predições anteriores à #10 seguem sem janela, e nelas o negativo prospectivo é rejeitado permanentemente (append-only, ADR-0015).
- **Concorrência limitada** por `PREDICT_MAX_CONCURRENCY` (default 2, `ge=1`): excedente falha rápido com **429** em vez de enfileirar na threadpool; inferência e SHAP rodam **fora de qualquer sessão/transação de banco** (ADR-0012/ADR-0014) — endpoint `def`, nunca `async def`.
- **Falha de persistência após inferência nunca retorna sucesso auditado**: o erro propaga no envelope comum e o retry com a mesma chave é seguro (inferência determinística).

Exemplo contra o ambiente do Quickstart:

```bash
curl -X POST http://127.0.0.1:8000/api/v1/predict \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: demo-0001' \
  -d '{
    "gender": "Female", "SeniorCitizen": 0, "Partner": "Yes", "Dependents": "No",
    "tenure": 12, "PhoneService": "Yes", "MultipleLines": "No",
    "InternetService": "Fiber optic", "OnlineSecurity": "No", "OnlineBackup": "Yes",
    "DeviceProtection": "No", "TechSupport": "No", "StreamingTV": "Yes",
    "StreamingMovies": "No", "Contract": "Month-to-month", "PaperlessBilling": "Yes",
    "PaymentMethod": "Electronic check", "MonthlyCharges": 89.5, "TotalCharges": 1074.0
  }'
```

## Outcome: `PATCH /api/v1/predictions/{id}/outcome` (issue #10)

Registro/correção do outcome de uma predição, idempotente e auditável (ADR-0005/0014):

- **Body**: `actual_churn` (bool), `observed_at` (opcional — o Telco não tem momento do evento; quando presente, exige offset UTC explícito: naive é 422), `expected_version` (int ≥ 0 — concorrência otimista) e `recorded_by` (autor auto-declarado enquanto a #17 não existe: trim, não vazio, ≤128; entra no hash canônico). A **origem nunca vem do cliente** — é derivada da predição (ADR-0006); campos extras são rejeitados (422).
- **`Idempotency-Key` obrigatória** (mesma regra do POST): a operação é (chave, predição, payload) — retry equivalente da mesma predição → **200** byte-idêntico sem reexecutar o update; mesma chave com payload divergente **ou** contra outra predição → **409** `idempotency_conflict`.
- **Concorrência otimista**: `expected_version` obsoleto → **409** `concurrency_conflict`, sem perder update. A resposta inclui `outcome.outcome_version` — leia daqui para montar o próximo PATCH.
- **Maturidade (ADR-0005)**: `actual_churn=false` prospectivo antes da janela completa → **409** `outcome_window_not_mature`, e a predição permanece censurada (`actual_churn` nulo nunca vira negativo confirmado).
- **404** `prediction_not_found` para id desconhecido. A primeira gravação seta `outcome_recorded_at`; correções a preservam e setam `outcome_updated_at` (linha do tempo administrativa, ADR-0005/0006).

Exemplo (continuando o POST acima):

```bash
curl -X PATCH http://127.0.0.1:8000/api/v1/predictions/<prediction_id>/outcome \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: outcome-0001' \
  -d '{"actual_churn": true, "observed_at": "2026-03-01T12:00:00Z", "expected_version": 0, "recorded_by": "analyst-a"}'
```

## Listagem: `GET /api/v1/predictions` (issue #10)

Histórico paginado das predições, para auditoria e conferência de outcomes; a fila de contato priorizada é a seção Worklist abaixo:

- **Default server-side (ADR-0006)**: sem parâmetros, a listagem traz **somente** predições `prospective` com identidade — linhas de `demo_backfill`/`historical_test` e predições anônimas (sandbox, `customer_id` nulo) nunca aparecem por default, mesmo com filtros que casariam. Origens explícitas listam sob pedido: `?origin=historical_test` ou `?origin=demo_backfill`.
- **Paginação estável (#40)**: `limit` (1–100, default 20) e `offset`; ordenação `score_at DESC` com tiebreak por `id` — páginas nunca repetem nem pulam linha sob empates. Fora da faixa → **422** no envelope comum.
- **Filtros**: `customer_id_ext` (trim aplicado), `model_version`, `has_outcome` (`true` = somente com outcome gravado; `false` = somente sem outcome gravado — censuradas ou ainda em observação; a censura formal com `censored_at` chega na #18) e `is_current` (projeção atual por cliente/origem).
- **Resposta**: `Page[PredictionSummary]` — `total`/`limit`/`offset` + itens com o `outcome` completo, incluindo `outcome_version` (o handle do próximo PATCH). `outcome_observed_at` é sempre reportado em UTC.

```bash
curl 'http://127.0.0.1:8000/api/v1/predictions?limit=20&offset=0'
curl 'http://127.0.0.1:8000/api/v1/predictions?origin=historical_test'  # backfill, sob pedido explícito
```

## Worklist: `GET /api/v1/worklist` (issue #18)

Fila de contato priorizada pela **cobrança mensal exposta** da predição vigente:

- **Exposição = `churn_probability × monthly_charges`**, computada pelo PostgreSQL em float8 — exatamente a expressão que o índice `ix_churn_predictions_exposure` armazena e ordena (`DESC NULLS LAST` + tiebreak `id` asc): ordenação e valor exposto saem da mesma expressão SQL e não podem driftar. `monthly_charges` é a coluna gerada do **snapshot gravado na row** (a verdade do scoring, não o valor corrente de `customer_services`); predição cujo snapshot não tem a feature vai **por último** e expõe `null` nos dois campos.
- **Default server-side (D21/ADR-0006)**: `origin=prospective` — filas de `demo_backfill`/`historical_test` só sob pedido explícito; somente linhas com identidade (sandbox anônima nunca entra, incondicionalmente) e somente a predição vigente (`is_current` não é parâmetro; predição supersedida some da fila e a nova re-ranqueia a vigência). Filtros opcionais: `risk_band` (`high|low`, contra a banda gravada na row — bandas finas são da #11) e `model_version`.
- **Capacidade (D20)**: `WORKLIST_CAPACITY` (env, default 20, `ge=1`) define o tamanho da página default; `limit` explícito segue 1–100 (`MAX_PAGE_SIZE`) e vence a capacidade. Edge: capacidade > 100 via env vale para a página default. `limit=0`/`101`, `offset` negativo ou banda desconhecida → **422** no envelope comum. `total` conta a base elegível inteira; páginas não repetem nem pulam linha (#40).
- **Limitação explícita espelhada do POST /predict (ADR-0009)**: a resposta traz `target_limitations` do manifesto ativo e `scope_note` da nota de escopo default (a mesma fonte do POST /predict) — a exposição ordena uma **probabilidade de label histórico** contra uma cobrança gravada: é uma fila de contato priorizada, nunca previsão de churn em horizonte futuro e nunca leitura de valor recuperado de qualquer intervenção. Sem modelo carregado → **503** no envelope.
- **Resposta**: `WorklistResponse` — `items` (`WorklistItem` = `PredictionSummary` + `monthly_charges` + `monthly_exposure`), `total`, `limit` (o limite efetivo) e `offset`.

```bash
curl 'http://127.0.0.1:8000/api/v1/worklist'
curl 'http://127.0.0.1:8000/api/v1/worklist?risk_band=high&limit=50&offset=20'
```

## Backfill: `python -m app.cli.backfill` (issue #10)

Popula a jornada local com o histórico rotulado do Telco, executado no venv do host, **fora do processo Uvicorn** (ADR-0016) — reutiliza os mesmos gates de carga do modelo, explicabilidade e serviços de persistência da API:

- **Origem explícita (D6/ADR-0006)**: `--origin historical_test` (default — pontua somente o split de teste congelado, `--split test`) ou `demo_backfill` (dataset inteiro, demonstração). Nunca `prospective` — o backfill é histórico rotulado, nunca produção.
- **Proveniência (D5)**: cada linha recebe `source_split_sha256` (digest do split pontuado — o mesmo congelado no manifesto quando modelo e dataset são os do treino) e `batch_id` determinístico (UUID5 de origem + dataset + split + modelo + seed). Re-execução do mesmo lote aborta com mensagem clara, sem duplicar (ADR-0014).
- **Outcome histórico (D6)**: `actual_churn` vem do rótulo `Churn`, `outcome_origin` é derivado da predição, `recorded_by="backfill-cli"` e `outcome_observed_at=NULL` (o Telco não tem momento do evento). O negativo histórico é gravável e nunca promovível — e o GET default o exclui dos KPIs (D7).
- **`--limit N`** pontua as N primeiras em ordem de `customerID`; **`--dry-run`** imprime o que seria pontuado sem persistir nada (funciona mesmo com o lote já gravado — é ferramenta de inspeção, não marca nem verifica o batch). Um **lote parcial** (`--limit`) ou um **run interrompido** no meio marca o batch como executado: o retry do mesmo lote aborta — para variar o recorte depois, é preciso limpar o lote (a tabela de batches é a #18).
- No monorepo, o CLI roda da **raiz** com `PYTHONPATH=backend` (o pacote `app` vive em `backend/`, o `training` na raiz) e `MODEL_PATH=models` (o default `/models` é o volume do Docker):

```bash
cd <raiz do monorepo>
PYTHONPATH=backend MODEL_PATH=models MODEL_VERSION=v1 \
  DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  python -m app.cli.backfill --origin historical_test --dry-run
PYTHONPATH=backend MODEL_PATH=models MODEL_VERSION=v1 \
  DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  python -m app.cli.backfill --origin historical_test
PYTHONPATH=backend MODEL_PATH=models MODEL_VERSION=v1 \
  DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  python -m app.cli.backfill --origin demo_backfill --limit 200
```

## Batch scoring: `python -m app.cli.batch` (issue #18)

Pontua o universo operacional de uma origem como batch reproduzível e retomável, no venv do host, **fora do processo Uvicorn** (ADR-0016) — reutiliza o mesmo gate de carga de modelo, universo e serviços de persistência da API:

- **Universo (D13/D14)**: clientes com snapshot corrente (`valid_to IS NULL`) em `customer_services` com `service_type="feature_snapshot"` **na origem do batch**; o `attributes` carrega as 19 features do contrato com valores JSON tipados — convenção que a ingestão bulk via CSV da [#22](https://github.com/adamsalves/predict-flow/issues/22) passa a seguir ao popular `feature_snapshot`. Feature obrigatória ausente ou não-numérica → item `failed` com o motivo no relatório (nunca silencioso).
- **Identidade e retomada (D2/ADR-0014)**: `--batch-key` define o `batch_id` determinístico (UUID5 de origem + modelo + chave) e o digest canônico (origem, `model_version`, conjunto ordenado de ids) é gravado no batch. A re-execução do **mesmo comando** retoma o ledger (re-tenta `pending`/`failed`) ou, com o batch já `completed`, reproduz o relatório sem escrever; universo divergente na retomada conflita — mudou o universo, nova chave.
- **`--dry-run`** carrega o modelo e imprime a identidade (`batch_id`, digest, contagens do universo) sem persistir nada — a identidade impressa é a mesma que a execução real com a mesma chave grava.
- **Chunks e autossaneamento (D3/D11)**: `BATCH_CHUNK_SIZE` (default 200) limita o trabalho não persistido que um crash pode perder; a gravação por item usa chave de idempotência (`uq_churn_predictions_idempotency_key`), então um crash entre o commit da predição e a marcação do ledger autossana na retomada, sem duplicar; a ativação das vigências é set-based e só acontece com o batch completo (incompleto nunca substitui a vigência anterior).
- **Origem**: `--origin prospective` (default), `demo_backfill` ou `historical_test`; o universo e todas as linhas pontuadas recebem a origem declarada.

| Exit | Significado |
|---|---|
| 0 | batch `completed` (0 falhas) ou replay no-op |
| 2 | uso/domínio: argparse, falha de carga do modelo, conflito de digest na retomada, corrida de ativação |
| 3 | batch `failed` por item — relatório lista ext+motivo; corrigir as snapshots e re-executar o mesmo comando retoma |
| 4 | erro de banco (`DBAPIError` — o write-path é a origem usual): **re-executar o mesmo comando é seguro em todo caso** — uma corrida de scoring em andamento mantém o batch em `scoring` (corrigir a snapshot ofensora e re-executar retoma; corrigir atributos não muda o digest, que cobre só origem + modelo + conjunto de ids); batch `completed` re-executa sem escrever |
| 1 | inesperado (traceback cru para diagnóstico) |

```bash
cd <raiz do monorepo>
PYTHONPATH=backend MODEL_PATH=models MODEL_VERSION=v1 \
  DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  python -m app.cli.batch --batch-key jornada-2026-12 --dry-run
PYTHONPATH=backend MODEL_PATH=models MODEL_VERSION=v1 \
  DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  BATCH_CHUNK_SIZE=50 \
  python -m app.cli.batch --batch-key jornada-2026-12 --origin prospective
```

## Ações de retenção: `/api/v1/actions` (issue #19)

CRUD idempotente das decisões de retenção sobre predições (ADR-0011/0014/0015):

- **`POST /api/v1/actions`** registra uma decisão contra uma predição identificada (sandbox anônimo não é acionável → **400** `prediction_not_actionable`; predição desconhecida → **404** `prediction_not_found`). Decisões executáveis (`direct`/`accepted`/`adjusted`) exigem `action_type` + `owner` e nascem `planned` (**201**); `rejected` (exige `decision_reason`) e `manual_review` não criam ação. `Idempotency-Key` obrigatória (ADR-0014): retry equivalente → **200** com o estado ATUAL da ação (nunca snapshot da primeira resposta), mesma chave com payload divergente ou contra outro alvo → **409** `idempotency_conflict`; a primeira escrita concorrente é arbitrada pelo banco (perdedor 409 ou replay — nunca duplicata).
- **`PATCH /api/v1/actions/{action_id}`** aplica transições de status (`done` carimba `executed_at`; `cancelled`/`failed` exigem `status_reason`) e de decisão (imutável, exceto a partir de `manual_review`) num único UPDATE condicionado a `expected_version` — versão obsoleta → **409** `concurrency_conflict`. Estados terminais (`done`/`cancelled`/`failed`) e a decisão `rejected` congelam os campos de execução/decisão; as notas continuam editáveis em qualquer estado.
- **`GET /api/v1/actions`** lista decisões paginadas (#40: `limit` 1–100, `created_at DESC` + tiebreak `id`), com filtros `status`, `action_type`, `decision`, `prediction_id`, `customer_id_ext` e `data_origin` — **sem default**: decisão é trabalho em qualquer origem, e identidade desconhecida devolve página vazia, não erro.
- **`GET /api/v1/actions/{action_id}`** devolve o estado corrente + histórico append-only (`created`/`updated`/`status_changed`, mais antigo primeiro — imutável por trigger, D5).
- Cada mutação aceita anexa **exatamente um evento de auditoria** na mesma transação; o snapshot de auditoria tem teto de 16 KB, estimado em bytes antes do INSERT (estouro → **400** `action_payload_too_large`, determinístico — a CHECK do banco fica como defesa final).

## Relatório "outcomes observados por ação": `GET /api/v1/actions/outcomes-report` (issue #19)

Contagens **descritivas** de outcomes observados por tipo de ação executada (ADR-0011 — leia também "Limites da evidência" no topo deste README):

- **O que conta**: ações com `status="done"` da origem pedida, agrupadas por `action_type`, com buckets que **particionam** o total — `churned` (`actual_churn=true`), `not_churned` (`false`), `censored` (observação formalmente censurada, sem outcome) e `without_outcome` (sem outcome gravado, janela em aberto inclusive). A soma dos buckets é sempre `done_actions`.
- **Contexto de seleção**: `actions_by_status` e `actions_by_decision` cobrem a população **inteira** da origem (qualquer status/decisão) — `rejected`/`manual_review` não têm ação e aparecem só em `actions_by_decision`. O que a seleção conta, a maturidade, a incerteza e a não-causalidade viajam na própria resposta, nas notas fixas (`selection_note`, `maturity_note`, `uncertainty_note`, `non_causal_note`).
- **Origem**: `data_origin` default `prospective` no servidor; filas de `demo_backfill`/`historical_test` só sob pedido explícito (`?data_origin=historical_test`). População vazia → **200** com `rows=[]` e contextos de contagem vazios, lidos como zeros (nunca erro) — sem **404** e sem **503** (nenhum modelo no caminho de leitura), apenas as respostas comuns {422, 500}.
- **Maturidade (ADR-0005)**: `not_churned` nunca conta janela em aberto — o negativo prospectivo só é gravado após a janela completa de outcome (CHECK do banco); a leitura não aplica critério de data próprio, lê o outcome que o lado de escrita aceitou.
- **Não-causalidade (ADR-0011)**: tratados e não-tratados não são comparáveis (diferem em risco, elegibilidade e critério de escolha) — os números são descritivos, **nunca** efeito, eficácia ou ROI da ação; retenção incremental exige desenho controlado, preferencialmente randomizado. As contagens são cruas e de amostra pequena: sem intervalo de confiança e sem leitura de taxa.

```bash
curl 'http://127.0.0.1:8000/api/v1/actions/outcomes-report'
curl 'http://127.0.0.1:8000/api/v1/actions/outcomes-report?data_origin=historical_test'
```

## Importação de clientes por CSV: `POST /api/v1/customers/import` (issue #22)

Endpoint administrativo da demo que alimenta clientes e snapshots de serviço a partir de um upload CSV (Telco-shaped: `customerID` + as 19 features do contrato), idempotente por `Idempotency-Key` (ADR-0014). O envelope é `multipart/form-data`: `file` (obrigatório), `dry_run` (obrigatório — sem a flag a requisição não passa de 422; um POST casual nunca escreve por acidente) e `author` (opcional, default `csv-import`, trimmed, 1–100 caracteres).

- **dry run** valida o arquivo inteiro contra o estado atual e responde **200** com o relatório do que ACONTECERIA — zero escritas, nem sequer registro de importação; repetível e determinístico.
- **import real** nasce **201** com o relatório do attempt que completou: contadores `inserted`/`updated`/`unchanged`/`invalid` (soma = `total`) mais `blank_skipped` (linhas em branco não consomem número), erros por linha (`field` + código congelado: `required`/`type`/`range`/`vocabulary`/`duplicate`/`ragged`) e a identidade do registro (`import_id`, `status=completed`). Linhas inválidas são reportadas, nunca escritas; a validação estrutural é da arquivo inteira (vazio, sem header, coluna desconhecida, bytes não-UTF-8 → **422** `import_invalid_file`; mais de 10 000 linhas → **422** `import_too_many_rows`; upload acima de 2 MiB → **413** `payload_too_large` antes de qualquer leitura/validação).
- **Retry e reimportação** (o arquivo é o payload): mesma chave + mesmo arquivo → **replay byte-idêntico** do relatório persistido (**200**, sem reprocessar nem duplicar); mesma chave + arquivo divergente → **409** `idempotency_conflict`; segunda chamada com a mesma chave ainda em curso → **409** `concurrency_conflict`; **chave nova + mesmo arquivo converge** — linhas já idênticas leem `unchanged` e escrevem nada. Um attempt que morre no meio retoma na próxima chamada idêntica: os chunks já commitados voltam como `unchanged`.
- **Origem e convenção**: linhas gravadas com `data_origin=demo_import` e snapshot de serviço na convenção `feature_snapshot` — é esse snapshot que o batch de scoring (issue #18) pontua depois. Linha inválida é reportada por linha, nunca escrita.
- **Limite do autor**: `author` identifica quem rodou a importação (auditabilidade do registro); cap de 100 caracteres, trimmed, nunca parte de qualquer identidade.

```bash
curl -F file=@data/raw/Telco-Customer-Churn.csv -F dry_run=true \
  -H 'Idempotency-Key: import-demo-1' http://127.0.0.1:8000/api/v1/customers/import
curl -F file=@data/raw/Telco-Customer-Churn.csv -F dry_run=false -F author=analyst-a \
  -H 'Idempotency-Key: import-demo-1' http://127.0.0.1:8000/api/v1/customers/import
```

> **Bloqueio de dados reais**: este endpoint é administrativo e **somente-local da demo** — não há autenticação nem autorização. Antes de qualquer dado real de cliente ou exposição além do localhost, o trabalho de identidade/autorização (issue #17) e a revisão de proteção específica deste endpoint são obrigatórios (ADR-0010).

## Leitura de clientes: `GET /api/v1/customers` e `GET /api/v1/customers/{customer_id_ext}` (issue #24)

O lado de leitura do registro de clientes: uma **listagem paginada** com busca e filtro de risco, e a **visão 360** de um cliente em um único request. Ambas são leitura pura — sem modelo, sem porta 503 — e de custo fixo (3 statements na lista, 6 no detalhe, provados pelo instrumento de contagem de statements dos testes): a resposta nunca escala queries com o volume.

- **Lista**: busca por **prefixo case-insensitive de `customer_id_ext`** (o termo é trimmed e os wildcards `%`/`_` são literais — o filtro significa "começa com o texto exato"), filtro **`risk_band`** (`high`/`low` — casa o cliente cuja QUALQUER predição vigente, uma por origem (ADR-0015), tem a banda; cliente sem predição nunca casa) e **paginação** `limit` 1–100 (default 20) com `offset` — itens ordenados por `customer_id_ext` ASC, sem repetição ou omissão entre páginas, e `total` cobrindo todo o universo da busca. Cada item carrega `current_predictions` com **uma entrada por origem**; lista vazia é o caso comum do cliente que nunca pontuou.
- **Visão 360** (`GET /api/v1/customers/{customer_id_ext}`, identidade **exata** — a busca da lista é difusa, o detalhe não): perfil + `services` (snapshots vigentes de serviço, `valid_to IS NULL`, por origem) + `current_predictions` (uma por origem, com `OutcomeState`) + `timeline` + `actions` + `timeline_total`. A timeline é a **janela recente** do histórico completo (`timeline_limit` default 10, máx 50); `timeline_total` é o tamanho total. `actions` é a janela recente das ações (`actions_limit` default 10, máx 50) e lista vazia é o honesto "nenhuma ação ainda". Seções opcionais vazias são dados, não erro.
- **Contratos do histórico completo**: a visão 360 entrega a janela recente em um request; o histórico completo continua nos seus próprios contratos paginados — **`GET /api/v1/predictions?customer_id_ext=<ext>`** (issue #10) para predições e **`GET /api/v1/actions?customer_id_ext=<ext>`** (issue #19) para ações (com o total de cada um).
- **Erros**: `customer_id_ext` desconhecido no detalhe → **404** `customer_not_found` no envelope comum; parâmetros fora da faixa (`limit`/`offset`/`risk_band`/`timeline_limit`/`actions_limit`) → **422** no envelope comum — nunca clamp silencioso.

```bash
curl 'http://127.0.0.1:8000/api/v1/customers?customer_id_ext=cust&risk_band=high&limit=5'
curl http://127.0.0.1:8000/api/v1/customers/cust-live-1
```

## Testes

Com Python 3.12+:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements-dev.txt -r backend/requirements-train.txt
pytest
```

Os locks de dev e treino são instalados juntos: os testes de `training/` exigem `pandas`, que ambos os locks pinnam explicitamente (no runtime ele também é dependência direta — o serving monta o frame de entrada do `predict_proba` — e chega ao resolver pela mesma versão, com paridade verificada — ADR-0017).

Sem Postgres disponível, o teste de health contra DB real é pulado automaticamente; com Postgres de pé (ex.: `docker compose up -d db`), ele executa de verdade. O teste de download do dataset Telco também se auto-pula offline.

O frontend tem suíte própria (vitest + jsdom, sem Chrome): `cd frontend && npm test -- --watch=false` roda os testes unitários com o gate de cobertura fixado no `angular.json` — o threshold é a **baseline medida do scaffold** (100% em statements, branches, functions e lines), então código novo sem teste falha o gate na config, não só na CI. A política de cobertura acompanha o job `frontend` da CI.

## Treino do modelo (seleção LR/RF)

O treino executa a seleção disciplinada de modelo (ADR-0004): a LogisticRegression baseline e os desafiantes RandomForest são treinados no mesmo Pipeline sklearn único, com splits estratificados por target e disjuntos por cliente, e comparados somente na validação — PR-AUC como métrica primária com incerteza bootstrap, calibração (Brier) como critério complementar. Em empate prático ou derrota, o baseline é mantido. A calibração é ajustada num sub-split de calibração extraído do treino e o método escolhido na validação; o threshold operacional (provisório, F1-máx na validação) também vem da validação; o teste é avaliado uma única vez, após o congelamento (ADR-0009). O manifesto completo registra comparativo, decisão e limitações (ADR-0002, ADR-0013, ADR-0017, ADR-0018):

```bash
python -m training.train
```

Os artefatos vão para `models/<version>/` (gitignored, ADR-0017): `model.joblib` + `model_meta.json`, com seed, commit, SHA-256 do dataset, licença, digests dos splits, versão e digest dos contratos de features e de fatores, comparativo do gate, calibração, threshold, métricas com incerteza e orçamento de treino. Ao final, os digests da versão são publicados em `models/publication_registry.json` — a fonte confiável separada do diretório do artefato (ADR-0017): a ativação exige o digest aprovado por esse registro, e a substituição conjunta de artefato+manifesto é rejeitada.

## Modelo ativo: ativação, verificação e rollback

O serving consome artefatos por um volume **somente leitura** (`./ml-artifacts:/models:ro`). O staging — copiar a versão e o registro confiável de `models/` para `ml-artifacts/` — é o processo explícito e auditável que publica uma versão para o serving (ADR-0003); o backend nunca escreve no volume.

No startup, o `ModelLoader` (`backend/app/services/model_loader.py`) executa os gates **nesta ordem**, todos antes do `joblib.load`:

1. presença do diretório da versão, do artefato e do manifesto;
2. procedência: SHA-256 do artefato e do manifesto conferidos contra o registro confiável (`publication_registry.json`, fora do diretório da versão) — substituição conjunta artefato+manifesto é rejeitada aqui;
3. estrutura do manifesto (versão de schema suportada, identidade da versão);
4. contratos: versão/digest/lista de features (ADR-0013), digest do schema de fatores (ADR-0018) e encoding do target (`No=0`, `Yes=1`) idênticos aos compilados na API;
5. ambiente: scikit-learn exatamente igual ao do treino e numpy/pandas no mesmo major (a paridade dos locks já é garantida em build — estes gates são a armadilha de runtime para artefatos treinados fora);
6. consistência: o digest de artefato declarado no manifesto confere com o registro confiável;
7. somente então `joblib.load`, e o objeto carregado precisa ser um scorer probabilístico com `classes_ == [0, 1]` — a classe positiva (churn) na posição de probabilidade que o serving lê.

A versão ativa é configuração (`MODEL_VERSION`, default `v1`), com digest confiável opcionalmente apontado por `MODEL_REGISTRY_PATH` (default: o registro na raiz do volume). `GET /api/v1/model/info` expõe versão, digests, contrato, threshold/calibração, métricas históricas e a limitação do target — sem caminhos locais nem dados sensíveis.

**Rollback** (ADR-0003): aponte `MODEL_VERSION` para a versão anterior e reinicie o backend:

```bash
MODEL_VERSION=v1 docker compose up -d --force-recreate backend
```

O rollback só é válido entre versões compatíveis com o contrato de features servido pela API — uma versão incompatível falha os gates e o startup aborta, como qualquer ativação inválida. API e futuros workers de batch usam exatamente a mesma validação (`load_active_model`).

As explicações locais seguem o DTO estável da ADR-0018 (`backend/app/services/explain.py`): contribuições lineares em log-odds para a LR e TreeSHAP em probabilidade para a RF, sempre top-k determinístico, reutilizando os componentes do Pipeline — preditivas, nunca causais (ADR-0011).

**Dataset**: IBM Telco Customer Churn — 7.043 clientes, um registro histórico por cliente, distribuído no repositório [`IBM/telco-customer-churn-on-icp4d`](https://github.com/IBM/telco-customer-churn-on-icp4d) sob Apache License 2.0. O SHA-256 do arquivo é fixado em `training/dataset.py` e verificado em toda execução.

**Rótulo histórico**: o manifesto e a saída do treino descrevem o Telco explicitamente como histórico, sem horizonte prospectivo — os scores são probabilidades do rótulo histórico, não "churn em X dias" (ADR-0009).

## Gates locais (pre-commit + script único)

Com as dependências instaladas (`pip install -r backend/requirements-dev.txt -r backend/requirements-train.txt`), habilite os hooks de estilo que rodam a cada commit:

```bash
pre-commit install
```

A cada commit, `ruff --fix`, `ruff format` e os hooks de higiene (trailing whitespace, newline final, YAML/JSON, arquivos grandes) rodam sobre os arquivos tocados, e o título da mensagem é validado no stage `commit-msg` (Conventional Commits, sem Node — seção [Lints de processo](#lints-de-processo)). Hooks com auto-fix **podem reescrever arquivos**: o commit falha e os arquivos saem como modificados — basta re-adicionar e commitar de novo (`git add -u`), comportamento padrão do pre-commit; estilo/formato ficam garantidos no commit, sem gate manual.

Antes do push, o gate completo é um comando único da raiz, na ordem da CI — `ruff check .` → `ruff format --check .` → `mypy` → paridade → proteção de artefatos → gates do frontend (quando a branch muda `frontend/` ou o `node_modules` já existe) → `pytest -q` —, falhando no primeiro erro. O pytest usa o `DATABASE_URL` do ambiente (exemplo com o Postgres local de pé na porta alternativa):

```bash
DATABASE_URL=postgresql+psycopg://predict:predict@127.0.0.1:5433/predict_flow \
  bash scripts/check_gates.sh
```

Sem `DATABASE_URL`, os testes que exigem Postgres pulam automaticamente (seção [Testes](#testes)) — o gate fica verde, mas cobre menos.

## Qualidade e locks de dependências

Os ambientes são reprodutíveis a partir de locks compilados com pip-tools (ADR-0017), em `backend/`:

- `requirements.txt` — runtime de produção (é o que a imagem Docker instala, sem deps de teste);
- `requirements-dev.txt` — runtime + testes, ruff, mypy, pre-commit, pytest-cov e pip-tools;
- `requirements-train.txt` — runtime + dependências de treino.

scikit-learn, joblib e shap são bibliotecas compartilhadas entre treino e serving (o treino serializa `model.joblib` e o serving carrega via `joblib.load` e gera explicações com SHAP): as versões exatas vivem no lock de runtime e a paridade entre treino e serving é verificada automaticamente.

Para atualizar os locks após mudar um `.in`, compile arquivo por arquivo com a mesma versão do Python da CI e da imagem (3.12). O `click<8.2` é pinado porque o pip-tools 7.5.1 registra flags espúrias no cabeçalho dos locks com click 8.2+:

```bash
docker run --rm -v "$PWD/backend:/src" -w /src python:3.12-slim \
  sh -c 'pip install "pip-tools==7.5.1" "click<8.2" && pip-compile requirements.in && pip-compile requirements-dev.in && pip-compile requirements-train.in'
```

Qualidade local (gate da CI = ruff + ruff format + mypy + pytest com cobertura + checks de paridade e proteção): o comando único da raiz é o `scripts/check_gates.sh` — instalação dos hooks e uso em [Gates locais](#gates-locais-pre-commit--script-único). Os comandos individuais continuam disponíveis:

```bash
ruff check .
ruff format --check .
mypy
pytest --cov --cov-report=term   # gate de cobertura: fail_under=90 (pyproject); baseline 95% medido em 2026-12-02
python scripts/check_dependency_parity.py
bash scripts/check_artifact_ignores.sh
```

Segurança e drift de schema também são gates da CI: `pip-audit` audita o ambiente instalado em cada PR (e em job semanal no `security.yml`, segunda-feira 06:00 UTC); `alembic check` (após `upgrade head`) falha se os models divergirem das migrações; e `actionlint` valida os workflows, com as actions de terceiros pinadas por SHA.

## Lints de processo

Título e corpo de PR/commit são validados mecanicamente, sem Node (issue #65). Os dois scripts são stdlib-only (nenhuma dependência nova) e o comportamento tem provas em `tests/process/`:

- **Título em Conventional Commits** — `scripts/check_commit_title.py` valida `type(scope): subject` (types: feat, fix, docs, style, refactor, perf, test, chore, ci, build, revert), subject obrigatório, sem ponto final no subject e sem marcador `WIP`/`TODO` no título; o formato `Revert "<original>"` do `git revert` é aceito como está. Roda em dois lugares: no hook `commit-msg` do pre-commit (instalado junto pelo `pre-commit install`) e na CI sobre o título do PR (o título do squash vira a mensagem do merge; no evento `push`/`workflow_call` o subject do HEAD é o validado).
- **Corpo do PR** — `scripts/check_pr_body.py`, no workflow `process-lints.yml`, exige a seção literal `## Critérios de aceite` do template e mecaniza a regra do incidente #57: um `Closes #N` / `Fixes #N` / `Resolves #N` cru no corpo (fora de code spans) é consultado na API do GitHub e **falha** se a issue ainda tiver qualquer critério `- [ ]` aberto — PR parcial de issue multi-PR usa `Part of #N` no corpo, ou o `Closes #N` dentro de code span (backticks/fence não disparam a consulta). Issue já fechada, 404 ou erro transitório de API passa com warning no log.

## Estrutura do monorepo

Convenções de código, regras de contribuição e contexto para agentes de IA estão em [AGENTS.md](AGENTS.md).

```
predict-flow/
├── .github/workflows/   # CI (ruff, mypy, smoke de treino, pytest + Postgres, frontend) e release por milestone
├── backend/
│   ├── app/
│   │   ├── api/v1/      # rotas (health)
│   │   ├── core/        # config (pydantic-settings)
│   │   ├── db/          # engine/sessão
│   │   ├── models/      # (fase ML)
│   │   ├── schemas/     # (fase ML)
│   │   └── services/    # (fase ML)
│   ├── tests/           # pytest do backend
│   ├── Dockerfile
│   └── requirements*.{in,txt}  # locks pip-tools (runtime, dev, train)
├── frontend/            # Angular standalone + PrimeNG (issue #12)
│   ├── src/app/core/    # infra singleton (interceptor de erro, config de API, preset de tema)
│   ├── src/app/features/  # jornadas: worklist, customer-detail, sandbox (+ not-found)
│   ├── src/types/       # alvo dos types gerados do OpenAPI (issue #11, ADR-0007)
│   ├── Dockerfile       # multi-stage: node build → nginx-unprivileged (SPA + proxy /api)
│   └── package-lock.json  # lock npm (entregável essencial)
├── training/            # ingestão, splits, pipeline, métricas, train CLI e seus testes
├── pyproject.toml       # ruff e mypy (raiz, cobre backend + training)
├── pytest.ini           # testpaths backend/tests + training/tests
├── scripts/             # checks de paridade de dependências e proteção de artefatos
├── docs/adr/            # decisões arquiteturais e científicas
└── docker-compose.yml   # backend + Postgres + frontend (demo local)
```

## Roadmap

Os milestones M1 (fundação) → M6 (extras) são rastreados nas [issues do GitHub](https://github.com/adamsalves/predict-flow/issues) e nos milestones do repositório.

## Versões e releases

- Versionamento semver atrelado aos milestones: cada milestone fecha um minor — M1 → `v0.1.0`, M2 → `v0.2.0`, ..., M5 (piloto) → `v1.0.0`; hotfixes dentro de um milestone usam patch (`v0.1.1`).
- A release é uma decisão de fechamento de milestone, não automática por merge. Quando o milestone fecha, dispara-se manualmente o workflow **release** (Actions → release) informando a versão sem o `v`.
- O workflow só executa com CI verde na `main` (reusa o workflow `ci`), cria a tag anotada `v<versão>` no HEAD da `main`, atualiza o [CHANGELOG.md](CHANGELOG.md) (Keep a Changelog, commitado de volta no repo) e publica a GitHub Release com notas geradas dos squash merges (Conventional Commits) e das issues encerradas no milestone.
- Recuperação: se um run falhar após o push da tag mas antes da release, delete a tag (`git push origin :refs/tags/v<versão>`) e dispare de novo; se falhar após o commit do changelog, o rerun detecta a entrada existente e pula direto para a tag/release.

## Quando disponíveis

Estas etapas entram em milestones futuros e serão documentadas aqui quando existirem:

- **Migrations (Alembic)** — a partir da #7
- **Verificação de integridade do artefato** — a partir da #8 (usada pelo readiness na #15)
