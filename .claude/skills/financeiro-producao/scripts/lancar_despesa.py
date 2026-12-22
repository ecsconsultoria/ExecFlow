"""Lanca uma despesa na PRODUCAO (rota oficial /financial/expenses/new).

Uso:
  python lancar_despesa.py <email> <senha> <descricao> <valor> <emissao> <vencimento> \
      <categoria_parcial> <centro_parcial> [fornecedor_parcial]

  - datas em YYYY-MM-DD; valor em "4700.00" (parse_brl da aplicacao)
  - categoria/centro/fornecedor sao buscados pelos ROTULOS reais do formulario
    (substring); fornecedor opcional (omitir = sem fornecedor)
  - aborta se o lancamento exato ja existir (anti-duplicidade)

Seguranca: credenciais so via argv (nunca em arquivo). Nao enviar paid_amount.
Rodar com PYTHONIOENCODING=utf-8.
"""
import re
import sys

import requests

BASE = "https://execflow-erp.onrender.com"
EMAIL, PASSWORD = sys.argv[1], sys.argv[2]
DESC, VALOR = sys.argv[3], sys.argv[4]
EMISSAO, VENCIMENTO = sys.argv[5], sys.argv[6]
CAT_PARCIAL, CC_PARCIAL = sys.argv[7], sys.argv[8]
SUP_PARCIAL = sys.argv[9] if len(sys.argv) > 9 else ""

s = requests.Session()
s.headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0 Safari/537.36")


def _token(html):
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if not m:
        raise RuntimeError("csrf_token nao encontrado")
    return m.group(1)


def _select_options(html, name):
    block = re.search(r'<select name="%s".*?</select>' % name, html, re.S)
    if not block:
        return []
    return re.findall(r'<option value="(\d*)"[^>]*>([^<]*)</option>', block.group(0))


def _find(opts, parcial):
    parcial = parcial.strip().lower()
    return next((v for v, lbl in opts if parcial and parcial in lbl.lower()), None)


# login
r = s.get(BASE + "/auth/login", timeout=60)
r = s.post(BASE + "/auth/login",
           data={"email": EMAIL, "password": PASSWORD, "csrf_token": _token(r.text)},
           headers={"Referer": BASE + "/auth/login"},
           allow_redirects=False, timeout=60)
if r.status_code != 302:
    print("LOGIN FALHOU"); sys.exit(1)
print("LOGIN OK")

# formulario -> csrf + ids reais
r = s.get(BASE + "/financial/expenses/new", timeout=60)
token = _token(r.text)
cat_id = _find(_select_options(r.text, "financial_category_id"), CAT_PARCIAL)
cc_id = _find(_select_options(r.text, "cost_center_id"), CC_PARCIAL)
sup_id = _find(_select_options(r.text, "supplier_id"), SUP_PARCIAL) or ""
print(f"ids: categoria={cat_id} centro={cc_id} fornecedor={sup_id or '-'}")
if not cat_id or not cc_id:
    print("CATEGORIA OU CENTRO NAO ENCONTRADO -> abortando"); sys.exit(1)

# anti-duplicidade
r = s.get(BASE + "/financial/expenses", timeout=60)
if DESC in r.text:
    print("DUPLICIDADE: descricao ja existe na lista -> abortando sem lancar")
    sys.exit(1)
print("sem duplicidade -> prosseguindo")

# POST
data = {
    "csrf_token": token, "description": DESC, "amount": VALOR,
    "emission_date": EMISSAO, "due_date": VENCIMENTO,
    "financial_category_id": cat_id, "cost_center_id": cc_id,
    "supplier_id": sup_id, "recurrence": "", "recurrence_until": "",
    "order_id": "", "purchase_order_id": "", "notes": "",
}
r = s.post(BASE + "/financial/expenses/new", data=data,
           headers={"Referer": BASE + "/financial/expenses/new"},
           allow_redirects=False, timeout=60)
print("POST ->", r.status_code, r.headers.get("Location") or "")
if r.status_code != 302:
    print("FALHOU:", re.sub(r"<[^>]+>", " ", r.text)[:400]); sys.exit(1)

# verificacao
r = s.get(BASE + "/financial/expenses", timeout=60)
n = len(re.findall(re.escape(DESC), r.text))
print("ocorrencias da descricao apos lancamento:", n)
print("STATUS: OK" if n == 1 else "STATUS: VERIFICAR MANUALMENTE")
