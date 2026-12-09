# Changelog

Todas as mudanças notáveis deste projeto são documentadas aqui, no formato [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/). O versionamento é [semver atrelado aos milestones](README.md#versões-e-releases) do projeto.

<!-- novas releases são inseridas imediatamente abaixo deste marcador -->
## [v0.3.0] - 2026-12-09

### Alterado
- fix(ci): changelog da release via PR (branch protection) (#91)
- fix(ci): extrair só o número de PR trailing no step de notas da release (#89)
- perf(api): predicado de is_current em coluna bare (listagem e despromoções) (#87)
- fix(ci): CHANGELOG em ordem crescente — inversão da inserção no awk do release (#86)
- feat(api): rotas GET de customers — lista e visão 360 (PR 2/2 da #24) (#85)
- feat(api): esquemas e consultas de clientes para lista e visão 360 (PR 1/2 da #24) (#84)
- feat(api): rota multipart de importação de clientes via CSV (PR 3/3 da #22) (#83)
- feat(api): motor de importação CSV com dedupe e retomada (PR 2/3 da #22) (#82)
- feat(db): schema do registro de importação CSV (PR 1/3 da #22) (#81)
- chore(ci): renomear job do process-lints para desambiguar o check-run (#79) (#80)
- feat(api): relatório "outcomes observados por ação" + README (PR 4/4 da #19) (#78)
- test(api): corrida de clientes distintos tolera 429 legítimo (#76) (#77)
- feat(api): rotas CRUD de ações de retenção (PR 3/4 da #19) (#75)
- feat(actions): serviço de decisões e ações de retenção (PR 2/4 da #19) (#74)
- feat(actions): schema de decisões e ações de retenção (PR 1/4 da #19) (#73)
- feat(api): GET /api/v1/worklist por cobrança mensal exposta (PR 4/4 da #18) (#72)
- chore(repo): lints de processo sem Node (título de commit e corpo de PR) (#70)
- chore(ci): hardening determinístico — pip-audit, alembic check, actionlint e actions pinadas por SHA (#69)
- chore(ci): gate de cobertura pytest-cov com fail_under=90 (#68)
- chore(repo): gates locais determinísticos — pre-commit e script único pré-push (#67)
- style(repo): formatar código com ruff format (passada única) (#66)
- feat(api): CLI de batch scoring com exit codes e recuperação abrupta (PR 3/4 da #18) (#64)
- test(api): corridas, espião e isolamento de origem do motor (PR 2b da #18) (#63)
- feat(api): motor de batch com retomada, digest e ativação consistente (PR 2a da #18) (#62)
- feat(db): schema de batch e coluna de exposição (PR 1/4 da #18) (#61)
- chore(repo): contexto local migra para .opencode/ com fluxo consolidado (#60)
- feat(backfill): CLI de backfill Telco segregado por origem (#58)
- feat(api): GET /predictions com paginação e filtros por origem (#57)
- feat(api): PATCH /predictions/{id}/outcome (#56)
- test(outcomes): provas determinísticas de corrida no registro de idempotência (#55)
- feat(api): serviço de outcome com idempotência por chave (#54)
- feat(api): carimbar janela de outcome simulada nas predições prospectivas (#53)
- feat(api): POST /api/v1/predict com fatores persistidos e idempotência (#52)
- chore(api): convenções transversais de erros, logs, sessão e paginação (#51)

### Issues encerradas
- [#9](https://github.com/adamsalves/predict-flow/issues/9) feat(api): POST /api/v1/predict com fatores de risco persistidos
- [#10](https://github.com/adamsalves/predict-flow/issues/10) feat(api): outcomes temporais + backfill segregado + GET /predictions
- [#19](https://github.com/adamsalves/predict-flow/issues/19) feat(api): decisões e ações de retenção + outcomes observados
- [#22](https://github.com/adamsalves/predict-flow/issues/22) feat(api): ingestão bulk de clientes via CSV
- [#40](https://github.com/adamsalves/predict-flow/issues/40) chore(api): convenções transversais de erros, logs, sessão e paginação
- [#50](https://github.com/adamsalves/predict-flow/issues/50) fix(ci): CHANGELOG em ordem crescente — awk insere antes do marcador em vez de depois
- [#59](https://github.com/adamsalves/predict-flow/issues/59) chore(repo): contexto local em .opencode/ com fluxo consolidado em WORKFLOW.md
- [#71](https://github.com/adamsalves/predict-flow/issues/71) perf(api): GET /predictions com .is_(True) pode perder o índice parcial de vigência
- [#76](https://github.com/adamsalves/predict-flow/issues/76) test(api): corrida de clientes distintos flakeia com 429 legítimo sob semáforo default

## [v0.2.0] - 2026-11-25

### Alterado
- feat(api): ModelLoader por volume + GET /api/v1/model/info (#49)
- feat(db): modelos SQLAlchemy + Alembic com colunas de outcome (#48)
- feat(ml): seleção LR/RF, explicabilidade e release versionado do modelo (#47)
- feat(ml): contrato científico, splits independentes + baseline LogisticRegression (#46)
- chore(ci): dependências reprodutíveis, lint/typecheck e proteção de artefatos (#45)
- docs(adr): formalizar decisões da revisão de arquitetura (#43)

### Issues encerradas
- [#5](https://github.com/adamsalves/predict-flow/issues/5) feat(ml): contrato científico, splits independentes + baseline LogisticRegression
- [#6](https://github.com/adamsalves/predict-flow/issues/6) feat(ml): seleção LR/RF, explicabilidade e release versionado do modelo
- [#7](https://github.com/adamsalves/predict-flow/issues/7) feat(db): modelos SQLAlchemy + Alembic com colunas de outcome
- [#8](https://github.com/adamsalves/predict-flow/issues/8) feat(api): ModelLoader por volume + GET /api/v1/model/info
- [#39](https://github.com/adamsalves/predict-flow/issues/39) chore(ci): dependências reprodutíveis, lint/typecheck e proteção de artefatos
- [#42](https://github.com/adamsalves/predict-flow/issues/42) docs(adr): formalizar decisões da revisão de arquitetura

## [v0.1.0] - 2026-11-17

### Alterado
- docs: AGENTS.md na raiz com convenções e contexto do projeto (#38)
- ci: workflow de release por milestone (tag, changelog, GitHub Release) (#37)
- chore: templates de PR e issues do GitHub (.github/) (#33)
- docs: README com setup, quickstart e limites da evidência (#31)
- ci: workflow de testes (pytest) com Postgres desde o primeiro PR (#30)
- chore: esqueleto do monorepo + docker-compose + health (#29)
- docs(adr): registrar as 11 ADRs arquiteturais (#27)
- chore: gitignore para .kimi-code/ (contexto local do projeto)
- Initial commit

### Issues encerradas
- [#1](https://github.com/adamsalves/predict-flow/issues/1) docs(adr): registrar as 11 ADRs arquiteturais
- [#2](https://github.com/adamsalves/predict-flow/issues/2) chore: esqueleto do monorepo + docker-compose + health
- [#3](https://github.com/adamsalves/predict-flow/issues/3) ci: workflow de testes (pytest) desde o primeiro PR
- [#4](https://github.com/adamsalves/predict-flow/issues/4) docs: README com setup e execução local
- [#26](https://github.com/adamsalves/predict-flow/issues/26) chore: AGENTS.md na raiz com convenções e contexto do projeto
- [#28](https://github.com/adamsalves/predict-flow/issues/28) chore: templates de PR e issues do GitHub (.github/)
- [#32](https://github.com/adamsalves/predict-flow/issues/32) chore: fluxo de release por milestone (tags, changelog, GitHub Release)

<!-- compare-links -->
[v0.3.0]: https://github.com/adamsalves/predict-flow/compare/v0.2.0...v0.3.0
[v0.2.0]: https://github.com/adamsalves/predict-flow/compare/v0.1.0...v0.2.0
[v0.1.0]: https://github.com/adamsalves/predict-flow/compare/303be8dfc031c037ab8026b4495beeedfaac847b...v0.1.0
