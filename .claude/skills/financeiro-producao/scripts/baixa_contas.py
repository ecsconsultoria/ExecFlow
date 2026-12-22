"""Baixa (marca como paga) contas na PRODUCAO pela rota oficial /financial/record/<id>/baixa.

Uso:
  python baixa_contas.py <email> <senha> <pagina> <descricao_substring> [paid_date]

  pagina: expenses | payables | receivables
    - expenses    -> /financial/expenses     (despesas)
    - payables    -> /financial/payables     (PO + despesas a pagar)
    - receivables -> /financial/receivables  (parcelas de SO)
  paid_date opcional (YYYY-MM-DD); omitir = padrao do app (hoje).

Regras:
  - so baixa linhas NAO pagas que casem a substring da descricao
  - NUNCA envia paid_amount (nao altera valor) nem payment_method (opcional)
  - aborta se o numero de alvos for 0; reporta cada baixa

Seguranca: credenciais so via argv. Rodar com PYTHONIOENCODING=utf-8.
"""
import re
import sys

import requests

BASE = "https://execflow-erp.onrender.com"
EMAIL, PASSWORD = sys.argv[1], sys.argv[2]
PAGINA, SUBSTR = sys.argv[3], sys.argv[4]
PAID_DATE = sys.argv[5] if len(sys.argv) > 5 else ""

PAGES = {
    "expenses": "/financial/expenses",
    "payables": "/financial/payables",
    "receivables": "/financial/receivables",
}
if PAGINA not in PAGES:
    print("pagina invalida; use:", "/".join(PAGES)); sys.exit(1)
PATH = PAGES[PAGINA]

s = requests.Session()
s.headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0 Safari/537.36")


def _token(html):
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    if not m:
        raise RuntimeError("csrf_token nao encontrado")
    return m.group(1)


# login
r = s.get(BASE + "/auth/login", timeout=60)
r = s.post(BASE + "/auth/login",
           data={"email": EMAIL, "password": PASSWORD, "csrf_token": _token(r.text)},
           headers={"Referer": BASE + "/auth/login"},
           allow_redirects=False, timeout=60)
if r.status_code != 302:
    print("LOGIN FALHOU"); sys.exit(1)
print("LOGIN OK")

# pagina alvo -> csrf + linhas
r = s.get(BASE + PATH, timeout=60)
token = _token(r.text)
print(f"GET {PATH} -> {r.status_code}")

alvos = []
for row in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
    if SUBSTR not in row:
        continue
    if "Paga" in row and "paga em" in row:
        continue  # ja baixada
    m = re.search(r'action="/financial/record/(\d+)/baixa"', row)
    if not m:
        print("LINHA SEM FORM DE BAIXA, pulando:", re.sub(r"\s+", " ", row)[:200])
        continue
    desc = re.search(r"font-medium[^>]*>\s*([^<]+)<", row)
    valor = re.search(r"R\$\s?[\d.,]+", row)
    print(f"alvo: id={m.group(1)} desc='{desc.group(1).strip() if desc else '?'}' "
          f"valor='{valor.group(0) if valor else '?'}'")
    alvos.append(m.group(1))

if not alvos:
    print("NENHUM ALVO NAO PAGO ENCONTRADO -> abortando"); sys.exit(1)

# baixa
for rid in alvos:
    data = {"csrf_token": token}
    if PAID_DATE:
        data["paid_date"] = PAID_DATE
    r = s.post(BASE + f"/financial/record/{rid}/baixa", data=data,
               headers={"Referer": BASE + PATH},
               allow_redirects=False, timeout=60)
    print(f"POST baixa id={rid} -> {r.status_code} Location: {r.headers.get('Location') or ''}")
    if r.status_code != 302:
        print("  FALHOU:", re.sub(r"<[^>]+>", " ", r.text)[:300]); sys.exit(1)

# verificacao
r = s.get(BASE + PATH, timeout=60)
print("verificacao:", r.status_code)
for row in re.findall(r"<tr[^>]*>(.*?)</tr>", r.text, re.S):
    if SUBSTR not in row:
        continue
    cells = [re.sub(r"\s+", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
    cells = [re.sub(r"<[^>]+>", "", c) for c in cells]
    print("  APOS:", cells)
print("STATUS: BAIXAS CONCLUIDAS")
