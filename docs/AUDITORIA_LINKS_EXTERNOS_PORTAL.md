# AUDITORIA ARQUITETURAL — PADRONIZAÇÃO DE LINKS EXTERNOS DO EXECFLOW ERP

> Data: 15/12/2026 · Escopo: links públicos de Quotation (RFQ), Sales Order (SO),
> Purchase Order (PO) e Schedule. **Somente leitura — nenhuma alteração de código,
> tabela, migration ou registro foi feita nesta etapa.**

---

## 1. Arquitetura atual

Todos os links públicos são servidos **pelo mesmo app Flask** (serviço Render
`execflow-erp`), exposto em 4 domínios:

| Domínio | DNS | Status (verificado em 15/12/2026) |
|---|---|---|
| `execflow-erp.onrender.com` | domínio padrão Render | ✅ ativo |
| `checkin.executivecarsp.com` | CNAME → execflow-erp.onrender.com | ✅ ativo (serve o app inteiro, inclusive `/auth/login`) |
| `quote.executivecarsp.com` | CNAME → execflow-erp.onrender.com | ❌ **TLS quebrado** (SSLError no handshake — links de orçamento NÃO abrem) |
| `portal.executivecarsp.com` | CNAME → execflow-erp.onrender.com | ✅ **já ativo** (serve o app, TLS ok) |

DNS do domínio raiz na HostGator (ns164/165); os 3 subdomínios são CNAMEs para o
mesmo serviço Render.

### 1.1 Rotas públicas existentes (blueprints)

Registradas em `app/blueprints/__init__.py`:

| Blueprint | Prefixo | Rotas | Documento | Host de uso |
|---|---|---|---|---|
| `public_quotes` | `/q` | `<number>/<token>` (GET) | RFQ HTML | `quote.executivecarsp.com` (**quebrado**) |
| | | `<number>/<token>/paypal` (GET) | redirect checkout PayPal | idem |
| | | `<number>/<token>/paypal/create-order` (POST, csrf-exempt) | SDK PayPal | idem |
| | | `<number>/<token>/paypal/capture` (POST, csrf-exempt) | captura → RFQ aprovado | idem |
| | | `<number>/<token>/pix` (POST, csrf-exempt) | cobrança Pix (Inter/estático) | idem |
| | | `<number>/<token>/pix/<txid>/status` (GET) | polling do QR Pix | idem |
| `public_so` | `/so-link` | `<order_id>/<token>` (GET, `?items=`) | agenda SO (HTML, sem preços) | `checkin.executivecarsp.com` |
| | | `<order_id>/<token>/pdf` (GET, `?lang=`) | PDF do SO (order_pdf) | idem |
| `public_po` | `/po-link` | `<po_id>/<token>` (GET, `?items=`) | agenda PO (HTML + check-in) | idem |
| | | `<po_id>/<token>/pdf` (GET, `?lang=`) | PDF da PO (purchase_order_pdf) | idem |
| | | `<po_id>/<token>/status` (POST, csrf-exempt) | check-in do motorista | idem |
| | | `<po_id>/<token>/revert` (POST, csrf-exempt) | reverte status do check-in | idem |
| `short_links` | `/l` | `/l/<code>` (base62, legado) | redirect agenda PO | `checkin` |
| | | `/l/so/<code>` (base62, legado) | redirect agenda SO | idem |
| | | `/l/p/<code>` (base36 minúscula) | redirect agenda PO | idem |
| | | `/l/s/<code>` (base36 minúscula) | redirect agenda SO | idem |
| `interpret` | `/r` | `/r/interpretar` (GET) | tela pública de teste (SEM token!) | host atual |

Observações:
- O RFQ **não tem PDF público** (só HTML; o PDF do orçamento é rota interna com login).
- O invoice (recibo) do SO é rota interna (`/orders/<oid>/receipt/<pid>/<lang>`) — não tem link público.
- A agenda PO reutiliza o **mesmo template** da agenda SO (`public_so/agenda.html`).
- Todas as rotas públicas de GET suportam `?items=` (filtro de itens, regra leniente) — implementado em `public_quotes`, `public_so` e `public_po`.

### 1.2 Tokens — geração, armazenamento, validação, expiração

| Item | Fato |
|---|---|
| Geração | `app/utils/__init__.py: make_client_token(id, secret)` = `HMAC-SHA256(SECRET_KEY, str(id)).hexdigest()[:24]` |
| Funções | `public_token(quote_id)` (`services/quote_html.py`), `so_token(order_id)` (`services/so_agenda.py`), `po_token(po_id)` (`services/po_agenda.py`) — **mesma função**, só o id muda |
| Armazenamento | **Nenhum** — não existe coluna de token em tabela alguma (verificado nos models) |
| Validação | `hmac.compare_digest(token, esperado)` + 404 em caso de falha (sem vazar existência) |
| Expiração | **Não expira** — um token válido permanece válido para sempre |
| Revogação | Não existe (soft-delete do registro torna o link 404) |
| Risco | Comprometimento do `SECRET_KEY` permite forjar qualquer token; **trocar a chave invalida TODOS os links já enviados** |
| Limitação p/ `/so/TOKEN` | O token atual **não contém o id** — é impossível localizar o registro a partir dele sem storage. O formato novo `/so/TOKEN` exige um token composto (ver §4) |

### 1.3 Códigos curtos (`/l/*`)

`services/short_link.py`: base62 legado (case-sensitive, quebra com lowercasing de
WhatsApp/Excel) e base36 minúscula (novo padrão). Codificam apenas o **id**; a
rota redireciona para `public_po.agenda`/`public_so.agenda` com o token HMAC.

### 1.4 Tabelas e campos envolvidos (nenhuma nova necessária)

| Tabela (model) | Campos relevantes | Uso no fluxo público |
|---|---|---|
| `quotes` (Quote) | `id`, `number`, `status`, `deleted_at`, `total_amount`, items/inclusions | RFQ HTML + pagamentos; `number` identifica o link; status muda para `aprovado` na captura PayPal |
| `quote_items` (QuoteItem) | `id`, `total_price` | filtro `?items=` e total da cobrança |
| `orders` (Order) | `id`, `number`, `status`, `deleted_at`, `quote_id`, `client_*` | agenda SO, PDF do SO |
| `order_items` (OrderItem) | `id`, `op_*` (dados operacionais) | conteúdo da agenda |
| `purchase_orders` (PurchaseOrder) | `id`, `number`, `status`, `deleted_at`, `order_id`, `supplier_id` | agenda/PDF da PO |
| `po_items` (POItem) | `id`, `op_*`, `op_driver_status*` (check-in) | conteúdo da agenda + check-in |
| `payment_receipts` (PaymentReceipt) | `receipt_number` | número do invoice (rota interna) |
| `financial_records` (FinancialRecord) | `reference = "order_payment:<id>"` | valores pagos no invoice |
| `audit_logs` (AuditLog) | entity/entity_id | captura PayPal logada (`log_activity`) |

### 1.5 Geração de documentos

| Documento | Serviço | Contexto |
|---|---|---|
| RFQ HTML | `services/quote_html.py → build_context()` | template `quotes/public_quote.html` (inclui JS de PayPal e Pix) |
| Agenda SO HTML | `services/so_agenda.py → build_agenda_context()` | template `public_so/agenda.html` |
| Agenda PO HTML | `services/po_agenda.py → build_agenda_context()` | **mesmo template** + check-in (`checkin_service`) |
| PDF do SO | `services/order_pdf.py → generate_order_pdf()` | internamente também `/orders/<oid>/pdf/<lang>` |
| PDF da PO | `services/purchase_order_pdf.py → generate_po_pdf()` | internamente também `/po/<id>/pdf` |
| PDF da agenda SO | `services/agenda_pdf.py` | rota interna `/orders/<oid>/agenda-pdf/<lang>` |
| Invoice (parcela) | `services/receipt_pdf.py` | rota interna, sem link público |

### 1.6 Templates envolvidos

- `app/templates/quotes/public_quote.html` — página pública do RFQ (identidade preto/dourado, PayPal/Pix, wire transfer).
- `app/templates/public_so/agenda.html` — agenda pública (SO e PO; check-in da PO com POSTs relativos a `/status` e `/revert`).
- `app/templates/interpret/interpret.html` — tela pública de teste (sem token — risco).

### 1.7 Onde os links são montados (UI/backend)

| Ponto | Arquivo | Link gerado |
|---|---|---|
| RFQ detail — "Copiar link" | `app/blueprints/quotes/routes.py` (detalhe) | `PUBLIC_QUOTE_BASE` + `/<number>/<token>` (produção: `quote.executivecarsp.com` → **quebrado**) |
| SO detail | `app/blueprints/orders/routes.py` (detalhe) | `agenda_url` (host atual), `agenda_short_url` (`/l/s/<base36>`), `agenda_public_url` (`checkin/so-link/<id>/<token>`), `pdf_public_base` (`checkin/so-link/<id>/<token>/pdf`), `quote_public_url` |
| PO detail | `app/blueprints/purchase_orders/routes.py` | `agenda_short_url` (`/l/p/`), `agenda_public_url` (`checkin/po-link/<id>/<token>`), `pdf_public_base` (`checkin/po-link/<id>/<token>/pdf`) |
| Config | `config.py` | `SHORT_BASE_URL` (default `https://checkin.executivecarsp.com`), `PUBLIC_QUOTE_BASE` (env), `BASE_URL` |
| PDFs | `services/quote_pdf.py` | `SITE_URL` (www — rodapé) e `_app_base_url()` com fallback hardcoded `https://execflow-erp.onrender.com` |
| WhatsApp/Email (SO/PO) | templates | usam URLs **internas** (`window.location.origin`) — não são afetados pela migração |

### 1.8 Integrações e dependências funcionais

- **Pagamentos do RFQ** (PayPal/Pix): rotas POST sob `/q/...` usam `url_for` relativo — funcionam em qualquer host/prefixo desde que a rota exista.
- **Check-in do motorista (PO)**: os POSTs `/status` e `/revert` são **relativos à página aberta** — continuam funcionando sob qualquer path novo.
- **Filtro `?items=`**: usado pelos botões "Copiar agenda"/"Copiar link" (SO, PO e RFQ).
- **Lowercasing de WhatsApp/Excel**: motivou os links `/l/p` e `/l/s` (base36); o novo formato de rota deve manter o token em caixa baixa e sem caracteres problemáticos.
- **Links já enviados** (e-mails, WhatsApp, PDFs antigos, printouts): dependem das rotas atuais continuarem respondendo — `/q/...`, `/so-link/...`, `/po-link/...`, `/l/*`.
- **Soft delete**: links de registros excluídos passam a 404 automaticamente.

---

## 2. Arquitetura proposta (portal)

Centralizar em `https://portal.executivecarsp.com` (domínio já ativo e com TLS ok):

| Novo caminho | Substitui | Documento |
|---|---|---|
| `/quote/<number>/<token>?items=...` | `/q/<number>/<token>` | RFQ HTML (+ rotas de pagamento `/paypal`, `/pix` sob o mesmo prefixo) |
| `/so/<token>?lang=pt\|en` | `/so-link/<id>/<token>/pdf` | PDF do SO |
| `/so/schedule/<token>?items=...` | `/so-link/<id>/<token>` | agenda do SO (HTML) |
| `/po/<token>?lang=pt\|en` | `/po-link/<id>/<token>/pdf` | PDF da PO |
| `/po/schedule/<token>?items=...` | `/po-link/<id>/<token>` | agenda da PO (HTML + check-in) |

HTML e PDF continuam no mesmo fluxo de acesso (mesmo host, token e query params).

### 2.1 O ponto crítico do `/so/TOKEN` e `/po/TOKEN`

O token atual (`HMAC(id)[:24]`) **não carrega o id** — não há como resolver
`/so/TOKEN` sem um lookup (não existe tabela de tokens, e criar uma violaria a
restrição de não alterar tabelas). Recomendação técnica:

**Token composto stateless** para os novos caminhos:
`<base36(id)>.<HMAC-SHA256(SECRET_KEY, "portal:<tipo>:<id>")[:24]>`

- Continua 100% stateless (sem tabela, sem expiração — mesmo modelo atual).
- O id vem embutido (base36 minúscula — imune a lowercasing).
- Prefixo `portal:` separa o namespace do HMAC antigo (não colide com os tokens
  legados, que continuam válidos nas rotas antigas).
- `/quote/<number>/<token>` não precisa disso (o `number` já identifica o RFQ —
  o token atual funciona como está).

---

## 3. Mapeamento de rotas (atual → nova)

| Atual | Nova (portal) | Observação |
|---|---|---|
| `quote.executivecarsp.com/q/<number>/<token>` | `portal.executivecarsp.com/quote/<number>/<token>` | mesmo token HMAC atual |
| `/q/<number>/<token>/paypal[/create-order\|/capture]` | `/quote/<number>/<token>/paypal[...]` | relativos ao novo prefixo |
| `/q/<number>/<token>/pix[/<txid>/status]` | `/quote/<number>/<token>/pix[...]` | idem |
| `/so-link/<id>/<token>/pdf?lang=` | `/so/<token_composto>?lang=` | novo token composto |
| `/so-link/<id>/<token>?items=` | `/so/schedule/<token_composto>?items=` | idem |
| `/po-link/<id>/<token>/pdf?lang=` | `/po/<token_composto>?lang=` | idem |
| `/po-link/<id>/<token>?items=` | `/po/schedule/<token_composto>?items=` | check-in incluído |
| `/po-link/<id>/<token>/status` e `/revert` | `/po/schedule/<token>/status` e `/revert` | POSTs relativos à página |
| `/l/*` (base62/base36) | permanecem inalterados | redirecionam para as rotas antigas (que continuam) |

---

## 4. Mapeamento de tabelas — impacto

**Nenhuma tabela nova, nenhuma coluna nova, nenhuma migration.** Tokens continuam
derivados (HMAC) — o formato composto usa apenas `id` + `SECRET_KEY`.

---

## 5. Dependências entre módulos

```
blueprints (rotas)
  ├─ public_quotes ── quote_html, paypal_service, inter_pix_service, static_pix_service, audit
  ├─ public_so ────── so_agenda, order_pdf, agenda_pdf
  ├─ public_po ────── po_agenda, purchase_order_pdf, checkin_service
  ├─ short_links ──── short_link, so_agenda, po_agenda
  └─ interpret ────── message_interpret, quote_html (tela de teste, sem token)

templates
  ├─ quotes/public_quote.html   (RFQ + pagamentos)
  └─ public_so/agenda.html      (SO + PO + check-in)

config → SHORT_BASE_URL, PUBLIC_QUOTE_BASE, BASE_URL, SECRET_KEY
```

O novo blueprint `public_portal` apenas **reutiliza** os serviços existentes
(quote_html, so_agenda, po_agenda, order_pdf, purchase_order_pdf, checkin_service)
— nenhuma lógica comercial de documento é tocada.

---

## 6. Riscos de implementação

| # | Risco | Mitigação |
|---|---|---|
| R1 | **Trocar o `SECRET_KEY`** invalida todos os links já enviados | Proibido durante e após a migração |
| R2 | Remover/alterar rotas antigas quebra links já distribuídos | Manter blueprints antigos intactos (aliases); não remover nesta fase |
| R3 | 301 das rotas antigas pode quebrar POSTs de check-in (redirect de POST vira GET em alguns clientes) | Não redirecionar `/status` e `/revert`; manter rotas antigas funcionando em paralelo |
| R4 | `quote.executivecarsp.com` está com TLS quebrado **hoje** — links de orçamento não abrem | Corrigir no Render (re-registrar custom domain) ou apontar `PUBLIC_QUOTE_BASE` para o portal imediatamente |
| R5 | Domínios públicos expõem o app inteiro (`/auth/login` responde em checkin e portal) | Recomendação: filtro de host (permitir só rotas públicas + login nesses domínios) — etapa futura, fora do escopo atual |
| R6 | Novo token composto vs tokens antigos — dois formatos circulando | Namespace HMAC distinto (`portal:`) e validação exclusiva nas rotas novas |
| R7 | Links gerados pela UI antiga continuam saindo com domínio antigo | Atualizar os builders da UI em etapa própria (Etapa 2), mantendo `/l/*` como estão |
| R8 | Tela `/r/interpretar` pública sem token | Fora do escopo desta migração; registrar no backlog de segurança |
| R9 | Caches de navegador/WhatsApp de URLs antigas | Rotas antigas continuam respondendo (R2) |

---

## 7. Plano de migração em etapas (aditiva — nada é removido)

**Etapa 0 — Infra (hoje, baixo esforço)**
- Corrigir o TLS de `quote.executivecarsp.com` no Render **ou** mudar
  `PUBLIC_QUOTE_BASE` em produção para `https://portal.executivecarsp.com`
  (restaura os links de orçamento imediatamente).
- Confirmar `portal.executivecarsp.com` como custom domain oficial no Render (já responde).

**Etapa 1 — Código: blueprint `public_portal` (novas rotas em paralelo)**
- Criar `app/blueprints/public_portal/` com:
  - `GET /quote/<number>/<token>` + rotas paypal/pix (reutiliza `public_quotes` via view compartilhada ou delegação);
  - `GET /so/<token>?lang=` → `generate_order_pdf`;
  - `GET /so/schedule/<token>?items=` → agenda SO;
  - `GET /po/<token>?lang=` → `generate_po_pdf`;
  - `GET /po/schedule/<token>?items=` → agenda PO;
  - `POST /po/schedule/<token>/status` e `/revert` (check-in).
- `make_portal_token(kind, id)` em `app/utils` (base36 + "." + HMAC `portal:`).
- Registrar blueprint com prefixo raiz; **zero alterações nas rotas existentes**.
- Testes novos (`tests/test_public_portal.py`) + suíte completa (baseline: 6 falhas pré-existentes em `test_decorators_and_audit.py`).

**Etapa 2 — UI: gerar links novos**
- `config.py`: `PORTAL_BASE_URL = https://portal.executivecarsp.com` (+ `.env.example`).
- RFQ detail: `public_url` → `/quote/<number>/<token>` no portal.
- SO detail: `pdf_public_base` → `/so/<token>`; agenda copiada → `/so/schedule/<token>`.
- PO detail: `pdf_public_base` → `/po/<token>`; agenda copiada → `/po/schedule/<token>`.
- Manter `SHORT_BASE_URL` e `/l/*` funcionando (links curtos continuam).

**Etapa 3 — Observação**
- Logar/contar acessos às rotas antigas (`/q`, `/so-link`, `/po-link`, `/l`) por 2–4 semanas para medir o uso residual dos links já enviados.

**Etapa 4 — Consolidação (opcional, com autorização)**
- Redirecionar GETs antigos → novos (exceto POSTs de check-in);
- decisão sobre manter/remover `/q`, `/so-link`, `/po-link` após o período de observação;
- filtro de host nos domínios públicos (R5).

---

## 8. Arquivos que precisarão ser modificados (na implementação)

| Arquivo | Mudança |
|---|---|
| `app/blueprints/__init__.py` | registrar `public_portal_bp` |
| `app/blueprints/public_portal/routes.py` | **novo** — rotas do portal (reusa serviços) |
| `app/utils/__init__.py` | `make_portal_token(kind, id)` |
| `config.py` | `PORTAL_BASE_URL` |
| `.env.example` | `PORTAL_BASE_URL` |
| `app/blueprints/quotes/routes.py` | gerar link `/quote/...` |
| `app/blueprints/orders/routes.py` | gerar `/so/...` e `/so/schedule/...` |
| `app/blueprints/purchase_orders/routes.py` | gerar `/po/...` e `/po/schedule/...` |
| `app/templates/quotes/detail.html` | botão "Copiar link" novo |
| `app/templates/orders/detail.html` | botões Link PDF/agenda novos |
| `app/templates/purchase_orders/detail.html` | idem |
| `tests/test_public_portal.py` | **novo** — cobertura das rotas novas |
| Render dashboard | custom domain `portal` (já ativo); corrigir TLS de `quote` |

**Não serão tocados:** `public_quotes`, `public_so`, `public_po`, `short_links`
(rotas antigas), serviços de documento, modelos/migrations, dados.

---

## 9. Estratégia para manter os links antigos funcionando

1. **Rotas antigas permanecem registradas e idênticas** (R2) — os tokens HMAC
   atuais continuam válidos nelas para sempre.
2. **`SECRET_KEY` intocada** (R1) — nenhum link já enviado morre.
3. **Sem redirect de POST** (R3) — check-in antigo continua funcionando.
4. **`/l/*` (base62/base36) inalterados** — links curtos antigos continuam
   redirecionando para as agendas.
5. **Domínios antigos permanecem no Render** — `checkin` segue ativo;
   `quote` precisa do reparo de TLS (Etapa 0) para os links de RFQ já enviados
   voltarem a abrir.
6. Novos links passam a ser gerados somente pela UI (Etapa 2) — convivência
   total entre os dois formatos.

---

## 10. Recomendação técnica

**Migração aditiva em paralelo** — criar o blueprint `public_portal` sem tocar
em nenhuma rota existente, com o **token composto** `base36(id).hmac("portal:…")`
para `/so` e `/po` (única forma stateless de resolver `/so/TOKEN` sem tabela nova).
Aprovar nesta ordem:

1. **Imediato**: reparar o TLS de `quote.executivecarsp.com` (ou apontar
   `PUBLIC_QUOTE_BASE` para o portal) — links de orçamento estão quebrados HOJE.
2. **Etapa 1** (código + testes) e **Etapa 2** (UI) com deploy na `v3`.
3. **Etapa 3** de observação antes de qualquer remoção/redirect (Etapa 4).

Risco global: baixo — a infraestrutura do portal já existe e todos os pontos de
integração (pagamentos, check-in, filtro de itens) são relativos ao host, não à rota.

*Auditoria somente-leitura — nenhuma alteração foi aplicada. Aguardando autorização para implementar.*
