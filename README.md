# Hisab

A Persian personal finance tracker built with Flask and SQLite.

## Local setup
1. Install Python 3.10+.
2. Create and activate a virtual environment (optional but recommended).
3. Install dependencies:
   `pip install -r requirements.txt`
4. Set environment variables before the first run:
   - `SECRET_KEY`: a long random value
   - `ADMIN_USERNAME`: defaults to `rootiper`
   - `ADMIN_PASSWORD`: required to create the initial administrator
   - `DATABASE_PATH`: optional; defaults to `instance/hisab.db`
5. Run `python app.py` and open `http://127.0.0.1:5000`.

On Termux, set variables in the shell before running. Example:
`export ADMIN_USERNAME=rootiper`
`export ADMIN_PASSWORD='choose-a-new-password'`
`export SECRET_KEY='replace-with-a-long-random-secret'`

## Railway
Add `SECRET_KEY`, `ADMIN_USERNAME`, and `ADMIN_PASSWORD` in Railway Variables.
For persistent data, attach a Railway Volume and set `DATABASE_PATH` to a path on that volume, e.g. `/data/hisab.db`.
Do not rely on the container filesystem for production persistence.

## Features
- User registration and login
- Private income/expense transactions
- Weekly chart and category totals
- Future planned expenses and mark-as-paid
- Excel export
- Admin user list and read-only inspection of each user's financial records
- Activity log
- Read-only SQL console (SELECT and safe PRAGMA only)

The initial admin is created only when no account with `ADMIN_USERNAME` exists and `ADMIN_PASSWORD` is set. Passwords are stored as Werkzeug password hashes.


## UI and typography
The interface uses the bundled IRANYekanXVF variable font. The `dots` axis is set to 2 and OpenType feature `ss02` is enabled globally, including form controls and chart labels.
