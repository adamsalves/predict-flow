# `core/` — contrato da base

Infraestrutura singleton por ADR-0019: configuração de API, HTTP e tema.
Nenhuma lógica de feature vive aqui, e não há store global — o estado de tela
vive em signals do componente/serviço da feature.

## Contrato de estados (loading · erro · vazio)

Por ADR-0008 ("toda tela define loading, erro e vazio") e ADR-0019 (estados
first-class), cada tela declara e testa os quatro estados. O que a BASE
entrega hoje:

- **erro** — normalizado na base: qualquer falha HTTP do backend vira uma única
  forma `ApiError` (o envelope `code/message/details/request_id` é parseado
  estruturalmente em `api-error-interceptor.ts`, sem DTO manual — ADR-0007),
  com mensagem de fallback. Nenhuma tela lida com a resposta crua.
- **resposta obsoleta** — descartada na base: `stale-response.ts` derruba
  respostas tardias de consultas supersadas (prova em `stale-response.spec.ts`);
  é o mecanismo único que os serviços de feature usam.
- **loading/vazio** — convenção na base; os componentes de apresentação chegam
  com as primeiras telas (#20 fila, #25 detalhe, #13 sandbox). Nada de
  componente especulativo em `shared/` antes do 3º uso (regra da ADR-0019).

## Fronteiras

- `features/` nunca importa de outra feature; infra compartilhada só vai para
  `shared/` depois do 3º uso.
- Labels de UI em pt-BR; código, comentários e docstrings em inglês
  (convenção do AGENTS.md da raiz).
