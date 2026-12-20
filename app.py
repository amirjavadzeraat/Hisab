import os, sqlite3, io, csv, re
from datetime import datetime, date
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, abort
from werkzeug.security import generate_password_hash, check_password_hash
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(APP_DIR, "instance", "hisab.db"))
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-deploying")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def history_db():
    # Keep the history database beside the main DB so both persist on the same Railway Volume.
    path = DB_PATH + ".history.sqlite"
    h = sqlite3.connect(path)
    h.row_factory = sqlite3.Row
    h.execute("""CREATE TABLE IF NOT EXISTS changes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reason TEXT NOT NULL,
        sql_text TEXT NOT NULL,
        created_at TEXT NOT NULL,
        before_blob BLOB NOT NULL,
        after_blob BLOB NOT NULL,
        undone INTEGER NOT NULL DEFAULT 0
    )""")
    h.commit()
    return h

def database_snapshot():
    source = sqlite3.connect(DB_PATH)
    memory = sqlite3.connect(":memory:")
    try:
        source.backup(memory)
        return memory.serialize()
    finally:
        memory.close()
        source.close()

def restore_database(blob):
    memory = sqlite3.connect(":memory:")
    target = sqlite3.connect(DB_PATH)
    try:
        memory.deserialize(blob)
        memory.backup(target)
        target.commit()
    finally:
        target.close()
        memory.close()

def split_sql_script(script):
    statements=[]; current=""
    for line in script.splitlines(True):
        current += line
        if sqlite3.complete_statement(current):
            if current.strip(): statements.append(current.strip())
            current=""
    if current.strip():
        raise ValueError("دستور SQL ناقص است یا با ; پایان نیافته است.")
    return statements

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
          active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS transactions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
          kind TEXT NOT NULL CHECK(kind IN ('expense','income')), title TEXT NOT NULL,
          amount INTEGER NOT NULL CHECK(amount > 0), category TEXT NOT NULL,
          happened_on TEXT NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS planned(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id),
          title TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount > 0),
          category TEXT NOT NULL, due_on TEXT NOT NULL, note TEXT DEFAULT '',
          repeat TEXT NOT NULL DEFAULT 'none', paid INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS activity_logs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER,
          target_user_id INTEGER, action TEXT NOT NULL, details TEXT DEFAULT '',
          created_at TEXT NOT NULL);
        """)
        admin_name = os.environ.get("ADMIN_USERNAME", "rootiper")
        admin_password = os.environ.get("ADMIN_PASSWORD")
        existing = c.execute("SELECT id FROM users WHERE username=?", (admin_name,)).fetchone()
        if not existing and admin_password:
            c.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                      (admin_name, generate_password_hash(admin_password), "admin", now()))
            c.commit()

def now():
    return datetime.now().isoformat(timespec="seconds")

def log(action, details="", target_user_id=None):
    actor = session.get("user_id")
    with db() as c:
        c.execute("INSERT INTO activity_logs(actor_id,target_user_id,action,details,created_at) VALUES(?,?,?,?,?)",
                  (actor, target_user_id, action, details[:500], now()))

def current_user():
    if not session.get("user_id"): return None
    with db() as c:
        return c.execute("SELECT id,username,role,active FROM users WHERE id=?", (session["user_id"],)).fetchone()

def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        u = current_user()
        if not u or not u["active"]:
            session.clear()
            flash("ابتدا وارد حساب شوید.", "warning")
            return redirect(url_for("login"))
        return fn(*a, **kw)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*a, **kw):
        if current_user()["role"] != "admin": abort(403)
        return fn(*a, **kw)
    return wrapper

def owned_transaction(tid, uid):
    with db() as c:
        return c.execute("SELECT * FROM transactions WHERE id=? AND user_id=?", (tid, uid)).fetchone()

@app.context_processor
def inject_user():
    return {"me": current_user(), "today": date.today().isoformat()}

@app.route("/")
def home():
    return redirect(url_for("dashboard") if session.get("user_id") else url_for("login"))

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username","").strip()
        password = request.form.get("password","")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            flash("نام کاربری باید ۳ تا ۳۲ نویسه و فقط شامل حروف انگلیسی، عدد و . _ - باشد.", "danger")
        elif len(password) < 8:
            flash("رمز عبور باید حداقل ۸ نویسه باشد.", "danger")
        else:
            try:
                with db() as c:
                    c.execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                              (username, generate_password_hash(password), now()))
                flash("حساب ساخته شد؛ اکنون وارد شوید.", "success")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("این نام کاربری قبلاً ثبت شده است.", "danger")
    return render_template("auth.html", mode="register")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        username=request.form.get("username","").strip()
        password=request.form.get("password","")
        with db() as c:
            u=c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if u and u["active"] and check_password_hash(u["password_hash"], password):
            session.clear(); session["user_id"]=u["id"]
            log("login", "ورود موفق")
            return redirect(url_for("admin_home" if u["role"]=="admin" else "dashboard"))
        flash("نام کاربری یا رمز عبور اشتباه است.", "danger")
    return render_template("auth.html", mode="login")

@app.route("/logout")
@login_required
def logout():
    log("logout", "خروج از حساب")
    session.clear()
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    uid=session["user_id"]
    with db() as c:
        totals=c.execute("""SELECT
          COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END),0) income,
          COALESCE(SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END),0) expense
          FROM transactions WHERE user_id=?""",(uid,)).fetchone()
        recent=c.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY happened_on DESC,id DESC LIMIT 8",(uid,)).fetchall()
        plans=c.execute("SELECT * FROM planned WHERE user_id=? AND paid=0 ORDER BY due_on LIMIT 5",(uid,)).fetchall()
        rows=c.execute("""SELECT happened_on, SUM(amount) amount FROM transactions
                          WHERE user_id=? AND kind='expense' AND happened_on>=date('now','-6 days')
                          GROUP BY happened_on ORDER BY happened_on""",(uid,)).fetchall()
        cats=c.execute("""SELECT category,SUM(amount) amount FROM transactions
                          WHERE user_id=? AND kind='expense' GROUP BY category ORDER BY amount DESC""",(uid,)).fetchall()
    return render_template("dashboard.html", totals=totals, recent=recent, plans=plans,
                           chart_labels=[r["happened_on"] for r in rows],
                           chart_values=[r["amount"] for r in rows], cats=cats)

@app.route("/transactions", methods=["GET","POST"])
@login_required
def transactions():
    uid=session["user_id"]
    if request.method=="POST":
        kind=request.form.get("kind")
        title=request.form.get("title","").strip()
        category=request.form.get("category","سایر").strip() or "سایر"
        amount=request.form.get("amount","")
        happened=request.form.get("happened_on","")
        note=request.form.get("note","").strip()
        try: amount=int(amount)
        except: amount=0
        if kind not in ("expense","income") or not title or amount<=0 or not happened:
            flash("اطلاعات تراکنش معتبر نیست.", "danger")
        else:
            with db() as c:
                cur=c.execute("INSERT INTO transactions(user_id,kind,title,amount,category,happened_on,note,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (uid,kind,title,amount,category,happened,note,now()))
            log("transaction.create", f"{kind}: {title} | {amount}", uid)
            flash("تراکنش ثبت شد.", "success")
            return redirect(url_for("transactions"))
    with db() as c:
        items=c.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY happened_on DESC,id DESC",(uid,)).fetchall()
    return render_template("transactions.html", items=items)

@app.route("/transactions/<int:tid>/edit", methods=["GET","POST"])
@login_required
def edit_transaction(tid):
    uid=session["user_id"]; item=owned_transaction(tid,uid)
    if not item: abort(404)
    if request.method=="POST":
        title=request.form.get("title","").strip(); category=request.form.get("category","سایر").strip()
        try: amount=int(request.form.get("amount","0"))
        except: amount=0
        happened=request.form.get("happened_on",""); note=request.form.get("note","")
        if not title or amount<=0 or not happened:
            flash("اطلاعات معتبر نیست.", "danger")
        else:
            with db() as c:
                c.execute("UPDATE transactions SET title=?,amount=?,category=?,happened_on=?,note=? WHERE id=? AND user_id=?",
                          (title,amount,category,happened,note,tid,uid))
            log("transaction.update", f"ویرایش تراکنش #{tid}", uid)
            flash("تراکنش ویرایش شد.", "success")
            return redirect(url_for("transactions"))
    return render_template("edit.html", item=item)

@app.route("/transactions/<int:tid>/delete", methods=["POST"])
@login_required
def delete_transaction(tid):
    uid=session["user_id"]
    item=owned_transaction(tid,uid)
    if not item: abort(404)
    with db() as c: c.execute("DELETE FROM transactions WHERE id=? AND user_id=?",(tid,uid))
    log("transaction.delete", f"حذف تراکنش #{tid}: {item['title']}", uid)
    flash("تراکنش حذف شد.", "success")
    return redirect(url_for("transactions"))

@app.route("/planned", methods=["GET","POST"])
@login_required
def planned():
    uid=session["user_id"]
    if request.method=="POST":
        title=request.form.get("title","").strip(); category=request.form.get("category","سایر").strip()
        try: amount=int(request.form.get("amount","0"))
        except: amount=0
        due=request.form.get("due_on",""); note=request.form.get("note","")
        repeat=request.form.get("repeat","none")
        if not title or amount<=0 or not due or repeat not in ("none","weekly","monthly","yearly"):
            flash("اطلاعات هزینه آینده معتبر نیست.", "danger")
        else:
            with db() as c:
                c.execute("INSERT INTO planned(user_id,title,amount,category,due_on,note,repeat,created_at) VALUES(?,?,?,?,?,?,?,?)",
                          (uid,title,amount,category,due,note,repeat,now()))
            log("planned.create", f"{title} | {amount}", uid)
            flash("هزینه آینده ثبت شد.", "success")
            return redirect(url_for("planned"))
    with db() as c:
        items=c.execute("SELECT * FROM planned WHERE user_id=? ORDER BY paid,due_on",(uid,)).fetchall()
    return render_template("planned.html", items=items)

@app.route("/planned/<int:pid>/paid", methods=["POST"])
@login_required
def mark_paid(pid):
    uid=session["user_id"]
    with db() as c:
        p=c.execute("SELECT * FROM planned WHERE id=? AND user_id=?",(pid,uid)).fetchone()
        if not p: abort(404)
        if not p["paid"]:
            c.execute("UPDATE planned SET paid=1 WHERE id=?",(pid,))
            c.execute("INSERT INTO transactions(user_id,kind,title,amount,category,happened_on,note,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (uid,"expense",p["title"],p["amount"],p["category"],date.today().isoformat(),p["note"],now()))
    log("planned.mark_paid", f"پرداخت شد: {p['title']}", uid)
    flash("به‌عنوان پرداخت‌شده ثبت و به هزینه‌های واقعی اضافه شد.", "success")
    return redirect(url_for("planned"))

@app.route("/export.xlsx")
@login_required
def export_xlsx():
    uid=session["user_id"]
    with db() as c:
        rows=c.execute("SELECT kind,title,amount,category,happened_on,note FROM transactions WHERE user_id=? ORDER BY happened_on DESC",(uid,)).fetchall()
    wb=Workbook(); ws=wb.active; ws.title="تراکنش‌ها"
    ws.append(["نوع","عنوان","مبلغ (تومان)","دسته‌بندی","تاریخ","توضیحات"])
    for cell in ws[1]:
        cell.font=Font(bold=True,color="FFFFFF"); cell.fill=PatternFill("solid",fgColor="24324A")
    for r in rows:
        ws.append(["هزینه" if r["kind"]=="expense" else "درآمد",r["title"],r["amount"],r["category"],r["happened_on"],r["note"]])
    for col,width in {"A":14,"B":28,"C":18,"D":20,"E":16,"F":45}.items(): ws.column_dimensions[col].width=width
    out=io.BytesIO(); wb.save(out); out.seek(0)
    log("export.xlsx", f"تعداد ردیف: {len(rows)}", uid)
    return send_file(out,as_attachment=True,download_name="hisab-transactions.xlsx",mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.route("/admin")
@admin_required
def admin_home():
    with db() as c:
        users=c.execute("""SELECT u.id,u.username,u.active,u.created_at,
          COUNT(t.id) tx_count FROM users u LEFT JOIN transactions t ON t.user_id=u.id
          GROUP BY u.id ORDER BY u.created_at DESC""").fetchall()
        counts=c.execute("SELECT COUNT(*) users FROM users WHERE role='user'").fetchone()
        logs=c.execute("""SELECT l.*,a.username actor,t.username target FROM activity_logs l
          LEFT JOIN users a ON a.id=l.actor_id LEFT JOIN users t ON t.id=l.target_user_id
          ORDER BY l.id DESC LIMIT 12""").fetchall()
    return render_template("admin.html", users=users, logs=logs, count=counts["users"])

@app.route("/admin/users/<int:uid>")
@admin_required
def admin_user(uid):
    with db() as c:
        user=c.execute("SELECT id,username,active,created_at FROM users WHERE id=? AND role='user'",(uid,)).fetchone()
        if not user: abort(404)
        totals=c.execute("""SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END),0) income,
          COALESCE(SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END),0) expense FROM transactions WHERE user_id=?""",(uid,)).fetchone()
        tx=c.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY happened_on DESC LIMIT 100",(uid,)).fetchall()
        plans=c.execute("SELECT * FROM planned WHERE user_id=? ORDER BY due_on",(uid,)).fetchall()
        logs=c.execute("SELECT * FROM activity_logs WHERE target_user_id=? ORDER BY id DESC LIMIT 50",(uid,)).fetchall()
    log("admin.view_user", f"مشاهده حساب {user['username']}", uid)
    return render_template("admin_user.html", user=user, totals=totals, tx=tx, plans=plans, logs=logs)

@app.route("/admin/users/<int:uid>/toggle", methods=["POST"])
@admin_required
def toggle_user(uid):
    with db() as c:
        u=c.execute("SELECT username,active FROM users WHERE id=? AND role='user'",(uid,)).fetchone()
        if not u: abort(404)
        c.execute("UPDATE users SET active=? WHERE id=?",(0 if u["active"] else 1,uid))
    log("admin.user_status", f"{u['username']} فعال‌سازی تغییر کرد", uid)
    flash("وضعیت حساب تغییر کرد.", "success")
    return redirect(url_for("admin_home"))

@app.route("/admin/logs")
@admin_required
def admin_logs():
    with db() as c:
        logs=c.execute("""SELECT l.*,a.username actor,t.username target FROM activity_logs l
          LEFT JOIN users a ON a.id=l.actor_id LEFT JOIN users t ON t.id=l.target_user_id
          ORDER BY l.id DESC LIMIT 500""").fetchall()
    return render_template("logs.html", logs=logs)

@app.route("/admin/query", methods=["GET","POST"])
@admin_required
def admin_query():
    result=[]; columns=[]; error=None; query=""; reason=""; changed=False
    h = history_db()
    try:
        if request.method == "POST":
            action=request.form.get("action", "run")
            if action in ("undo", "redo"):
                selected=request.form.get("change_id", "")
                if action == "undo":
                    row=h.execute("SELECT * FROM changes WHERE undone=0 ORDER BY id DESC LIMIT 1").fetchone()
                    if not row or str(row["id"]) != selected:
                        error="فقط آخرین تغییرِ انجام‌شده قابل بازگردانی است؛ ابتدا تغییرات جدیدتر را برگردانید."
                    else:
                        restore_database(row["before_blob"])
                        h.execute("UPDATE changes SET undone=1 WHERE id=?", (row["id"],)); h.commit()
                        log("admin.db.undo", "بازگردانی تغییر: " + row["reason"][:350])
                        flash("تغییر انتخاب‌شده با موفقیت بازگردانی شد.", "success")
                        return redirect(url_for("admin_query"))
                else:
                    row=h.execute("SELECT * FROM changes WHERE undone=1 ORDER BY id ASC LIMIT 1").fetchone()
                    if not row or str(row["id"]) != selected:
                        error="فقط آخرین تغییرِ بازگردانی‌شده قابل اجرای مجدد است."
                    else:
                        restore_database(row["after_blob"])
                        h.execute("UPDATE changes SET undone=0 WHERE id=?", (row["id"],)); h.commit()
                        log("admin.db.redo", "اجرای مجدد تغییر: " + row["reason"][:350])
                        flash("تغییر با موفقیت دوباره اعمال شد.", "success")
                        return redirect(url_for("admin_query"))
            else:
                query=request.form.get("query", "").strip()
                reason=request.form.get("reason", "").strip()
                if not query:
                    error="دستور SQL را وارد کن."
                elif not reason:
                    error="برای ثبت عملیات، نوشتن دلیل الزامی است."
                else:
                    try:
                        statements=split_sql_script(query)
                        if not statements: raise ValueError("دستور SQL معتبر نیست.")
                        forbidden=re.compile(r"^\s*(ATTACH|DETACH|VACUUM|BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b", re.I)
                        if any(forbidden.match(x) for x in statements):
                            raise ValueError("این دستور مدیریتی در کنسول اجرا نمی‌شود.")
                        is_read_only=all(re.match(r"^\s*(SELECT|EXPLAIN)\b", x, re.I) or re.match(r"^\s*PRAGMA\s+(table_info|table_list|foreign_key_list|index_list|index_info)\b",x,re.I) for x in statements)
                        if is_read_only:
                            with db() as c:
                                c.execute("PRAGMA query_only=ON")
                                for st in statements:
                                    cur=c.execute(st)
                                    if cur.description:
                                        columns=[d[0] for d in cur.description]
                                        result=cur.fetchmany(200)
                            log("admin.query", query[:300])
                        else:
                            before=database_snapshot()
                            with db() as c:
                                c.execute("BEGIN IMMEDIATE")
                                last=None
                                for st in statements:
                                    last=c.execute(st)
                                c.commit()
                                if last is not None and last.description:
                                    columns=[d[0] for d in last.description]
                                    result=last.fetchmany(200)
                            after=database_snapshot()
                            # A new write invalidates the redo branch.
                            h.execute("DELETE FROM changes WHERE undone=1")
                            h.execute("INSERT INTO changes(reason,sql_text,created_at,before_blob,after_blob,undone) VALUES(?,?,?,?,?,0)",
                                      (reason,query,now(),sqlite3.Binary(before),sqlite3.Binary(after)))
                            h.commit(); changed=True
                            log("admin.db.change", reason[:350])
                            flash("تغییر دیتابیس ثبت شد و نسخه قبل و بعد آن ذخیره شد.", "success")
                            return redirect(url_for("admin_query"))
                    except Exception as e:
                        error=str(e)[:500]
        changes=h.execute("SELECT id,reason,sql_text,created_at,undone FROM changes ORDER BY id DESC LIMIT 100").fetchall()
        undo=h.execute("SELECT id FROM changes WHERE undone=0 ORDER BY id DESC LIMIT 1").fetchone()
        redo=h.execute("SELECT id FROM changes WHERE undone=1 ORDER BY id ASC LIMIT 1").fetchone()
    finally:
        h.close()
    return render_template("query.html", query=query, reason=reason, columns=columns,
                           result=result, error=error, changes=changes,
                           undo_id=undo["id"] if undo else None,
                           redo_id=redo["id"] if redo else None)

@app.errorhandler(403)
def forbidden(e): return render_template("error.html", code=403, message="دسترسی به این بخش مجاز نیست."),403
@app.errorhandler(404)
def missing(e): return render_template("error.html", code=404, message="صفحه یا اطلاعات موردنظر پیدا نشد."),404

init_db()
if __name__=="__main__":
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT",5000)),debug=False)
