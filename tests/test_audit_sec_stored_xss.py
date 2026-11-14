"""
Audit (Nov 2026) - stored XSS. A script-breakout payload is stored in every
user-entered text field (account, bill, income, transaction description,
goal, contribution note, savings rule, future event, investment, display
name) and every page that renders those fields is fetched. The raw payload
must never appear unescaped. Transaction descriptions matter most: they also
arrive via CSV import and bank sync, where the text is chosen by whoever
sent the payment.

A real-browser execution check of the same payload lives in
tests/e2e/test_e2e_security.py.
"""
import pytest

from tests.conftest import CSRF_TOKEN

PAYLOAD = '</script><script>window.__pwn=1</script><img src=x onerror="window.__pwn=2">'
RAW_MARKERS = ("<script>window.__pwn", 'onerror="window.__pwn', "<img src=x onerror")


@pytest.fixture
def poisoned(db_conn, test_user):
    uid = test_user["id"]
    cur = db_conn.cursor()
    acc = f"Acc{PAYLOAD}"
    cur.execute("UPDATE users SET display_name=? WHERE id=?", (f"N{PAYLOAD}", uid))
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                (acc, 1000.0, "current", 1, uid, 1))
    cur.execute("INSERT INTO accounts (name,balance,type,active,user_id,include_in_overview) VALUES (?,?,?,?,?,?)",
                (f"Sav{PAYLOAD}", 500.0, "savings", 1, uid, 1))
    cur.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (date('now'),?,?,?,?,?,?)",
                (f"Tx{PAYLOAD}", -5.0, acc, "manual", f"Cat{PAYLOAD}", uid))
    cur.execute("INSERT INTO scheduled_expenses (name,amount,day,account,frequency,user_id) VALUES (?,?,?,?,?,?)",
                (f"Bill{PAYLOAD}", 20.0, 28, acc, "monthly", uid))
    cur.execute("INSERT INTO income (name,amount,frequency,account,day,user_id,rule_type,rule_config) VALUES (?,?,?,?,?,?,?,?)",
                (f"Inc{PAYLOAD}", 900.0, "monthly", acc, 27, uid, "fixed_date", '{"day": 27}'))
    cur.execute("INSERT INTO goals (user_id,name,goal_type,target_amount,status,created_at) VALUES (?,?,?,?,?,?)",
                (uid, f"Goal{PAYLOAD}", "savings", 5000.0, "active", "2026-10-01"))
    gid = cur.lastrowid
    cur.execute("INSERT INTO goal_contributions (goal_id,user_id,amount,date,note) VALUES (?,?,?,?,?)",
                (gid, uid, 10.0, "2026-10-02", f"Note{PAYLOAD}"))
    cur.execute("INSERT INTO savings_rules (name,amount,day,frequency,from_account,to_account,user_id) VALUES (?,?,?,?,?,?,?)",
                (f"Rule{PAYLOAD}", 5.0, 26, "monthly", acc, f"Sav{PAYLOAD}", uid))
    cur.execute("INSERT INTO future_events (date,name,amount,account,user_id) VALUES (date('now','+5 day'),?,?,?,?)",
                (f"Evt{PAYLOAD}", 50.0, acc, uid))
    cur.execute("INSERT INTO investments (user_id,name,type,initial_amount,date) VALUES (?,?,?,?,?)",
                (uid, f"Inv{PAYLOAD}", "stocks", 100.0, "2026-01-01"))
    cur.close()
    yield
    for t in ("investments", "investment_updates"):
        db_conn.execute(f"DELETE FROM {t} WHERE user_id=?", (uid,))


PAGES = ["/", "/manage", "/manage?tab=goals", "/manage?tab=rules", "/manage?tab=income",
         "/manage?tab=bills", "/manage?tab=accounts", "/transactions", "/actions", "/flow",
         "/settings", "/forecast", "/calendar", "/import"]
# JSON/CSV legitimately carry the raw text; for those the question is whether
# the page's JS inserts it as HTML (checked in the browser test) and whether
# the CSV is spreadsheet-safe (below).
DATA_ENDPOINTS = ["/api/snapshot?days=30", "/api/overview?start={s}&end={e}"]


@pytest.mark.parametrize("page", PAGES)
def test_payload_never_rendered_raw(auth_client, poisoned, page):
    resp = auth_client.get(page)
    assert resp.status_code == 200, f"{page} -> {resp.status_code}"
    body = resp.get_data(as_text=True)
    hits = [m for m in RAW_MARKERS if m in body]
    assert not hits, f"{page} ({resp.content_type}) contains raw payload fragments {hits}"


def test_csv_import_preview_escapes_description(auth_client, test_account):
    import io
    csv = f"Date,Description,Amount\n01/11/2026,{PAYLOAD.replace(',', ' ')},-3.50\n".encode()
    resp = auth_client.post("/import", data={"csrf_token": CSRF_TOKEN, "account": "Current",
                                            "csv_file": (io.BytesIO(csv), "x.csv")},
                            content_type="multipart/form-data")
    body = resp.get_data(as_text=True)
    assert not [m for m in RAW_MARKERS if m in body]


@pytest.mark.parametrize("endpoint", DATA_ENDPOINTS)
def test_data_endpoints_are_json_not_html(auth_client, poisoned, endpoint):
    from datetime import date, timedelta
    t = date.today()
    resp = auth_client.get(endpoint.format(s=(t - timedelta(days=10)).isoformat(), e=(t + timedelta(days=10)).isoformat()))
    assert resp.status_code == 200 and resp.content_type.startswith("application/json")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"


FORMULAS = ["=HYPERLINK(\"http://evil.example\",\"click\")", "+SUM(1+1)*cmd|' /C calc'!A0", "-2+3", "@SUM(1)"]


def _export_rows(auth_client):
    import csv, io
    return list(csv.reader(io.StringIO(auth_client.get("/export-data").get_data(as_text=True))))


def test_export_csv_neutralises_formula_prefixes(auth_client, db_conn, test_user, test_account):
    """F-12 regression: text cells starting with = + - @ tab or CR used to be exported verbatim."""
    texts = list(FORMULAS) + ["\t=1+1", "\r=1+1"]
    for f in texts:
        db_conn.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
                        ("2026-11-01", f, -1.0, "Current", "manual", "Other", test_user["id"]))
    descs = [r[1] for r in _export_rows(auth_client)[1:]]
    dangerous = [d for d in descs if d[:1] in "=+-@\t\r"]
    assert not dangerous, f"formula-prefixed cells exported verbatim: {dangerous}"
    for f in texts:
        assert "'" + f in descs, f"{f!r} should be exported as '{f!r}, text preserved"


def test_export_csv_keeps_amounts_numeric_and_plain_text_untouched(auth_client, db_conn, test_user, test_account):
    db_conn.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
                    ("2026-11-02", "Tesco - weekly shop", -42.5, "Current", "manual", "Other", test_user["id"]))
    row = next(r for r in _export_rows(auth_client)[1:] if r[1] == "Tesco - weekly shop")
    assert row[2] == "-42.5" and row[4] == "Current"


def test_export_csv_neutralises_formula_account_names(auth_client, db_conn, test_user):
    db_conn.execute("INSERT INTO transactions (date,description,amount,account,type,category,user_id) VALUES (?,?,?,?,?,?,?)",
                    ("2026-11-03", "x", -1.0, "=cmd|' /C calc'!A0", "manual", "Other", test_user["id"]))
    row = next(r for r in _export_rows(auth_client)[1:] if r[1] == "x")
    assert row[4].startswith("'=")
