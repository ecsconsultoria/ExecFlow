---
name: financeiro-producao
description: Padrão para LANÇAR despesas/lançamentos e BAIXAR contas (RFQ, SO, PO e Despesa) na PRODUÇÃO do ExecFlow, via rotas HTTP oficiais com sessão autenticada. Usar sempre que o usuário pedir para lançar, registrar ou baixar/pagar qualquer conta no ExecFlow.
---

# Financeiro em Produção — Lançar e Baixar contas (ExecFlow)

Procedimento padrão para operações financeiras na **produção** (`https://execflow-erp.onrender.com`).
NUNCA usar INSERT direto no banco: sempre pelas rotas oficiais do app (validação, `company_id` e `log_activity` automáticos).

## 1. Pré-requisitos

- **Credenciais**: o usuário deve fornecer e-mail + senha da produção. Pedir se não vierem junto.
  - NUNCA gravar credenciais em arquivo do projeto nem em script — passar por `sys.argv` (ficam só em memória/transcript).
  - Ao final, sempre sugerir ao usuário **trocar a senha** (foi exposta no chat).
- **Python**: `AI_Projects/venv/Scripts/python.exe` + lib `requests` (já instalada).
- **Console**: rodar SEMPRE com `PYTHONIOENCODING=utf-8` (console Windows cp1252 quebra com "→"/acentos).
- Scripts auxiliares prontos: `scripts/lancar_despesa.py` e `scripts/baixa_contas.py` (adaptar conforme o caso).

## 2. Autenticação (sempre igual)

1. `GET https://execflow-erp.onrender.com/auth/login` → extrair `name="csrf_token" value="..."`
2. `POST /auth/login` com `{email, password, csrf_token}` + header **`Referer: https://execflow-erp.onrender.com/auth/login`**
3. Esperar `302` (Location `/`). Se `Location` contiver `change-password` → **abortar** (conta exige troca de senha).

⚠️ O login é em **`/auth/login`** (prefixo `/auth`), não `/login` (404).
⚠️ Todo POST exige o header **`Referer`** apontando para a própria página — sem ele, Flask-WTF responde `400 "The referrer header is missing"`.
⚠️ Existe rate-limit de login (`login_rate_limiter`) — não repetir logins em loop.

## 3. Mapa de operações por módulo

| Pedido | Módulo | Operação real | Rota |
|---|---|---|---|
| "Lançar despesa" | Despesa | Criar `FinancialRecord` tipo `expense` | `POST /financial/expenses/new` |
| "Baixar/pagar despesa" | Despesa | Baixa do FR | `POST /financial/record/<id>/baixa` |
| "Baixar parcela SO" | SO | Baixa do FR espelho (`order_payment:`) | `POST /financial/record/<id>/baixa` |
| "Baixar parcela PO" | PO | Baixa do FR espelho (`po_payment:`) | `POST /financial/record/<id>/baixa` |
| "Lançar/baixar RFQ" | RFQ | ⚠️ RFQ **não tem** financeiro (nasce no SO/PO) | Perguntar ao usuário o que ele quer (aprovar RFQ? criar SO?) |

### 3.1 Criar despesa — `POST /financial/expenses/new`

1. `GET /financial/expenses/new` → extrair `csrf_token` e os **IDs reais de produção** dos `<select>`:
   - `financial_category_id` (achar a opção pelo rótulo, ex.: "Pró-Labore")
   - `cost_center_id` (ex.: "Administrativo")
   - `supplier_id` (se o usuário quiser vincular; padrão pro-labore = vincular fornecedor da pessoa)
2. **Checagem de duplicidade**: `GET /financial/expenses` e procurar descrição/valor do lançamento exato. Se já existir → **abortar e reportar** (não lançar duplicado).
3. POST com: `csrf_token`, `description`, `amount` ("4700.00"), `emission_date` e `due_date` (`YYYY-MM-DD`), ids extraídos, `supplier_id` (ou ""), `recurrence=""`, `recurrence_until=""`, `order_id=""`, `purchase_order_id=""`, `notes=""` + header `Referer: .../financial/expenses/new`.
4. Esperar `302` → `Location: /financial/expenses`. Depois `GET` na lista e confirmar **1 ocorrência** nova (descrição + valor), sem duplicar.

### 3.2 Baixar conta — `POST /financial/record/<id>/baixa`

1. Localizar o(s) id(s): `GET` na página do módulo — `/financial/expenses` (despesas), `/financial/payables` (PO + despesas a pagar), `/financial/receivables` (parcelas de SO) — e extrair `action="/financial/record/<id>/baixa"` das linhas alvo.
2. **Escopo exato**: baixar SOMENTE as linhas pedidas (filtro por descrição) e apenas as **não pagas** (status Pendente/Vencida — pular "Paga"/"paga em").
3. POST com **apenas** `csrf_token` + `Referer`:
   - `paid_date` → omitir = padrão do app (data de hoje). Se o usuário pedir outra data, enviar `paid_date=YYYY-MM-DD`.
   - `paid_amount` → **NUNCA enviar** (enviar altera o valor gravado da conta).
   - `payment_method` → opcional (omitir = fica vazio; padrão das baixas anteriores).
4. Esperar `302` e verificar na lista que a linha passou para **"Paga" / "paga em <data>"**.
5. Baixa é sensível: existe estorno para despesas (`POST /financial/expenses/<id>/estornar`), mas a via preferida é acertar antes de confirmar.

## 4. Regras de segurança (obrigatórias)

- [ ] Somente leitura antes de escrever: sempre listar/inspecionar o estado atual antes do POST
- [ ] Checagem de duplicidade antes de CRIAR (abortar se o lançamento exato já existe)
- [ ] Escopo exato do pedido: só os registros citados pelo usuário, nunca "tudo que aparecer"
- [ ] Baixar apenas contas não pagas
- [ ] Não enviar `paid_amount` na baixa (preserva o valor)
- [ ] Confirmar com o usuário valores/datas divergentes do que foi pedido (ex.: valor já existente diferente)
- [ ] Verificar pós-operação e reportar: id, descrição, valor, status antes/depois, data usada
- [ ] Credenciais só via argv; sugerir troca de senha ao final
- [ ] Não commitar scripts com credenciais; não fazer deploy nesta skill

## 5. Relatório final padrão

Tabela com o que foi feito (módulo, descrição, valor, datas, status antes → depois), confirmação de ausência de duplicidade, aviso de que a auditoria do sistema registrou, e o lembrete de trocar a senha quando credenciais foram compartilhadas.

## 6. Fatos verificados (produção, out/2026)

- Catálogo: categoria "Pró-Labore" (id 2, filha de "Pessoal"), centro "Administrativo" (id 1), fornecedor "Anderson Nobre" (id 26). **Sempre reextrair ids do formulário** — não confiar em ids fixos.
- Despesas de pro-labore pagas em 06/10/2026: ids 233 (R$ 4.700,00, 30/09/2026) e 201 (R$ 3.025,00, 14/09/2026).
