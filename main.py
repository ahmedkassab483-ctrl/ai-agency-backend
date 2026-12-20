import os
import json
import sqlite3
import requests
from datetime import datetime
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel
from typing import Optional

app = FastAPI(title="AI Agency Backend")

# ================== الإعدادات والمفاتيح ==================
GEMINI_KEY = os.getenv("GEMINI_KEY", "")
TG_TOKEN = os.getenv("TG_TOKEN", "")
TG_CHAT = os.getenv("TG_CHAT", "")
FREELANCER_TOKEN = os.getenv("FREELANCER_TOKEN", "")
API_SECRET = os.getenv("API_SECRET", "change-me-123")
APP_URL = os.getenv("APP_URL", "https://your-app.onrender.com")  # رابط Render بتاعك
DATABASE_URL = os.getenv("DATABASE_URL", "")  # اختياري: Postgres (Supabase/Neon)
DB_FILE = "agency.db"

# ================== قاعدة البيانات ==================
def get_db():
    if DATABASE_URL:
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(DATABASE_URL)
        conn.autocommit = True
        return conn, True
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn, False

def q(conn, is_pg):
    return "%s" if is_pg else "?"

def init_db():
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)

    cur.execute(f"""
    CREATE TABLE IF NOT EXISTS projects (
        id INTEGER PRIMARY KEY {"SERIAL" if is_pg else "AUTOINCREMENT"},
        ext_id TEXT,
        title TEXT,
        client TEXT,
        budget REAL,
        score REAL,
        suggested_price REAL,
        proposal TEXT,
        status TEXT,
        url TEXT,
        created_at TEXT
    )
    """)
    cur.execute(f"""
    CREATE TABLE IF NOT EXISTS ledger (
        id INTEGER PRIMARY KEY {"SERIAL" if is_pg else "AUTOINCREMENT"},
        type TEXT,
        amount REAL,
        note TEXT,
        created_at TEXT
    )
    """)
    cur.execute(f"""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)
    conn.commit()
    conn.close()

init_db()

# ================== أدوات مساعدة ==================
def check_auth(x_api_key: Optional[str]):
    if API_SECRET and x_api_key != API_SECRET:
        raise HTTPException(status_code=401, detail="Unauthorized")

def call_gemini(prompt: str) -> str:
    if not GEMINI_KEY:
        return "0"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_KEY}"
    try:
        r = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=30
        )
        data = r.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as e:
        print("Gemini error:", e)
        return "0"

def send_telegram(text: str, project_id: int = None):
    if not TG_TOKEN or not TG_CHAT:
        return
    payload = {"chat_id": TG_CHAT, "text": text, "parse_mode": "Markdown"}
    if project_id:
        payload["reply_markup"] = {
            "inline_keyboard": [[
                {"text": "✅ موافقة وتقديم العرض", "callback_data": f"approve:{project_id}"},
                {"text": "❌ رفض", "callback_data": f"reject:{project_id}"}
            ]]
        }
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json=payload,
            timeout=15
        )
    except Exception as e:
        print("Telegram error:", e)

# ================== جلب وتقديم مشاريع Freelancer ==================
def fetch_freelancer_projects(limit=10):
    headers = {}
    if FREELANCER_TOKEN:
        headers["Freelancer-OAuth-V1"] = FREELANCER_TOKEN
    url = f"https://www.freelancer.com/api/projects/0.1/projects/active/?limit={limit}&job_details=true"
    try:
        r = requests.get(url, headers=headers, timeout=25)
        return r.json().get("result", {}).get("projects", [])
    except Exception as e:
        print("Freelancer fetch error:", e)
        return []

def get_freelancer_self_id():
    if not FREELANCER_TOKEN:
        return None
    headers = {"Freelancer-OAuth-V1": FREELANCER_TOKEN}
    try:
        r = requests.get("https://www.freelancer.com/api/users/0.1/self/", headers=headers, timeout=20)
        return r.json().get("result", {}).get("id")
    except Exception:
        return None

def place_bid(project_ext_id: str, amount: float, proposal: str, period: int = 7):
    if not FREELANCER_TOKEN:
        return False, "No Freelancer token"
    bidder_id = get_freelancer_self_id()
    if not bidder_id:
        return False, "Could not get bidder_id"

    headers = {"Freelancer-OAuth-V1": FREELANCER_TOKEN}
    url = "https://www.freelancer.com/api/projects/0.1/bids/"
    payload = {
        "project_id": int(project_ext_id),
        "bidder_id": int(bidder_id),
        "amount": float(amount),
        "period": int(period),
        "milestone_percentage": 100,
        "description": proposal
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=25)
        if r.status_code in (200, 201):
            return True, r.json()
        return False, r.text
    except Exception as e:
        return False, str(e)

# ================== نماذج الإدخال ==================
class LedgerIn(BaseModel):
    type: str  # income | expense
    amount: float
    note: str = ""

class ManualProjectIn(BaseModel):
    title: str
    client: str = "Manual"
    budget: float = 0
    status: str = "Won"

# ================== المسارات (Endpoints) ==================
@app.get("/")
def root():
    return {"status": "AI Agency API is running", "time": datetime.now().isoformat()}

@app.get("/dashboard")
def dashboard(x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    today = datetime.now().strftime("%Y-%m-%d")
    month = datetime.now().strftime("%Y-%m")

    cur.execute(f"SELECT COALESCE(SUM(amount),0) FROM ledger WHERE type='income' AND created_at LIKE {q(conn,is_pg)}", (f"{today}%",))
    today_income = float(cur.fetchone()[0])

    cur.execute(f"SELECT COALESCE(SUM(amount),0) FROM ledger WHERE type='income' AND created_at LIKE {q(conn,is_pg)}", (f"{month}%",))
    month_income = float(cur.fetchone()[0])

    cur.execute(f"SELECT COALESCE(SUM(amount),0) FROM ledger WHERE type='expense' AND created_at LIKE {q(conn,is_pg)}", (f"{month}%",))
    month_expense = float(cur.fetchone()[0])

    cur.execute("SELECT COUNT(*) FROM projects WHERE status='Bid Sent'")
    active_bids = int(cur.fetchone()[0])

    cur.execute("SELECT COUNT(*) FROM projects WHERE status='Won'")
    won = int(cur.fetchone()[0])

    cur.execute("SELECT COUNT(*) FROM projects WHERE status IN ('Won','Lost')")
    closed = int(cur.fetchone()[0])

    win_rate = round((won / closed) * 100, 1) if closed else 0.0
    conn.close()

    return {
        "today_profit": today_income,
        "month_profit": month_income - month_expense,
        "month_income": month_income,
        "month_expense": month_expense,
        "active_bids": active_bids,
        "win_rate": win_rate
    }

@app.get("/projects")
def get_projects(x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM projects ORDER BY id DESC")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    conn.close()
    return rows

@app.post("/scan")
def scan_projects(x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    items = fetch_freelancer_projects(limit=10)
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)
    added = 0

    for item in items:
        ext_id = str(item.get("id", ""))
        title = item.get("title", "")
        budget = (item.get("budget") or {}).get("minimum") or 0
        seo = item.get("seo_url", "")
        url = f"https://www.freelancer.com/projects/{seo}" if seo else ""

        # تأكد إن المشروع مش متكرر
        cur.execute(f"SELECT id FROM projects WHERE ext_id = {p}", (ext_id,))
        if cur.fetchone():
            continue

        # تقييم الذكاء الاصطناعي
        prompt = f"""Rate this freelance project from 0 to 10 for a Python/Web/AI developer.
Reply strictly as JSON: {{"score": number, "reason": "short", "suggested_price": number}}
Title: {title}
Budget: {budget}"""
        ai_raw = call_gemini(prompt)
        score, reason, suggested = 0.0, "", budget
        try:
            cleaned = ai_raw.strip().replace("```json", "").replace("```", "")
            parsed = json.loads(cleaned)
            score = float(parsed.get("score", 0))
            reason = parsed.get("reason", "")
            suggested = float(parsed.get("suggested_price", budget))
        except Exception:
            try:
                score = float(ai_raw.split()[0])
            except Exception:
                score = 0.0

        if score >= 6.0:
            # توليد مسودة عرض
            proposal_prompt = f"Write a short, professional proposal in English for this Freelancer project: {title}. Budget: {budget}. Max 100 words."
            proposal = call_gemini(proposal_prompt)

            cur.execute(
                f"INSERT INTO projects (ext_id, title, client, budget, score, suggested_price, proposal, status, url, created_at) VALUES ({p},{p},{p},{p},{p},{p},{p},{p},{p},{p})",
                (ext_id, title, "Freelancer Client", budget, score, suggested, proposal, "New", url, datetime.now().isoformat())
            )
            conn.commit()
            cur.execute(f"SELECT id FROM projects WHERE ext_id = {p}", (ext_id,))
            new_id = cur.fetchone()[0]
            added += 1

            send_telegram(
                f"🆕 *مشروع جديد* (تقييم {score}/10)\n"
                f"📌 {title}\n"
                f"💰 الميزانية: ${budget} | مقترح: ${suggested}\n"
                f"📝 {reason}\n"
                f"🔗 {url}",
                project_id=new_id
            )

    conn.close()
    return {"scanned": len(items), "added": added}

@app.post("/projects/{project_id}/approve")
def approve_project(project_id: int, x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)
    cur.execute(f"SELECT ext_id, suggested_price, proposal FROM projects WHERE id = {p}", (project_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Project not found")

    ext_id, amount, proposal = row
    ok, info = place_bid(ext_id, amount, proposal or "I can do this project efficiently.")
    status = "Bid Sent" if ok else "Bid Failed"
    cur.execute(f"UPDATE projects SET status = {p} WHERE id = {p}", (status, project_id))
    conn.commit()
    conn.close()
    return {"ok": ok, "status": status, "info": str(info)[:300]}

@app.post("/projects/{project_id}/reject")
def reject_project(project_id: int, x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)
    cur.execute(f"UPDATE projects SET status = 'Lost' WHERE id = {p}", (project_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

class StatusIn(BaseModel):
    status: str  # Won / Lost

@app.post("/projects/{project_id}/status")
def set_project_status(project_id: int, body: StatusIn, x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)
    cur.execute(f"SELECT suggested_price FROM projects WHERE id = {p}", (project_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "Not found")

    cur.execute(f"UPDATE projects SET status = {p} WHERE id = {p}", (body.status, project_id))
    if body.status == "Won":
        amount = float(row[0] or 0)
        cur.execute(
            f"INSERT INTO ledger (type, amount, note, created_at) VALUES ({p},{p},{p},{p})",
            ("income", amount, f"Project #{project_id} won", datetime.now().isoformat())
        )
    conn.commit()
    conn.close()
    return {"ok": True}

@app.get("/ledger")
def get_ledger(x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM ledger ORDER BY id DESC")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    conn.close()
    return rows

@app.post("/ledger")
def add_ledger(item: LedgerIn, x_api_key: Optional[str] = Header(None)):
    check_auth(x_api_key)
    conn, is_pg = get_db()
    cur = conn.cursor()
    p = q(conn, is_pg)
    cur.execute(
        f"INSERT INTO ledger (type, amount, note, created_at) VALUES ({p},{p},{p},{p})",
        (item.type, item.amount, item.note, datetime.now().isoformat())
    )
    conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    data = await request.json()
    callback = data.get("callback_query")
    if callback:
        action, pid = callback["data"].split(":")
        pid = int(pid)
        if action == "approve":
            conn, is_pg = get_db()
            cur = conn.cursor()
            p = q(conn, is_pg)
            cur.execute(f"SELECT ext_id, suggested_price, proposal FROM projects WHERE id = {p}", (pid,))
            row = cur.fetchone()
            if row:
                ok, _ = place_bid(row[0], row[1], row[2])
                status = "Bid Sent" if ok else "Bid Failed"
                cur.execute(f"UPDATE projects SET status = {p} WHERE id = {p}", (status, pid))
                conn.commit()
            conn.close()
            send_telegram(f"✅ تم تنفيذ الموافقة على المشروع #{pid}")
        elif action == "reject":
            conn, is_pg = get_db()
            cur = conn.cursor()
            p = q(conn, is_pg)
            cur.execute(f"UPDATE projects SET status = 'Lost' WHERE id = {p}", (pid,))
            conn.commit()
            conn.close()
            send_telegram(f"❌ تم رفض المشروع #{pid}")
    return {"ok": True}