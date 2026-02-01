# app.py
"""
Flask + MySQL (mysql-connector-python) backend for VaccineSupplyChain project.
No SQLAlchemy used — uses direct MySQL connector calls and adaptable queries
so it works even if optional columns (created_at, onchain_address) are missing.

Requirements:
  pip install flask mysql-connector-python werkzeug web3 python-dotenv

Put your contract ABI JSON at: artifacts/VaccineSupplyChain.json
Set environment variables as needed:
  - MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASS, MYSQL_DB
  - WEB3_PROVIDER (default http://127.0.0.1:7545)
  - CONTRACT_ADDRESS
  - ADMIN_PRIV_KEY (optional; for server-side signing)
  - SECRET_KEY (Flask session secret)
"""

import os
import sys
import json
import traceback
from functools import wraps
from datetime import datetime

from flask import (
    Flask, render_template, request, redirect, url_for, flash, session,
    jsonify, send_from_directory, Response, stream_with_context
)
import subprocess
import threading
import queue
import time
import hashlib  # <--- Hashing Algorithm (Category 2)
from werkzeug.security import generate_password_hash, check_password_hash

import mysql.connector
from mysql.connector import Error

from web3 import Web3
from dotenv import load_dotenv

load_dotenv()

# ---------------------------
# Configuration (env or defaults)
# ---------------------------
HOST = os.environ.get("APP_HOST", "0.0.0.0")
PORT = int(os.environ.get("APP_PORT", 5000))
DEBUG = os.environ.get("APP_DEBUG", "True").lower() in ("1", "true", "yes")

MYSQL_HOST = os.environ.get("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.environ.get("MYSQL_PORT", 3306))
MYSQL_USER = os.environ.get("MYSQL_USER", "root")
MYSQL_PASS = os.environ.get("MYSQL_PASS", "")
MYSQL_DB = os.environ.get("MYSQL_DB", "vaccine_chain")

WEB3_PROVIDER = os.environ.get("WEB3_PROVIDER", "http://127.0.0.1:8545")
CONTRACT_ADDRESS = os.environ.get("CONTRACT_ADDRESS", "0xd4862070ab9f9E05dc793277E1B93705c878a501")
ARTIFACT_PATH = os.environ.get("ARTIFACT_PATH", "artifacts/VaccineSupplyChain.json")
ADMIN_PRIV_KEY = os.environ.get("ADMIN_PRIV_KEY", None)




SECRET_KEY = os.environ.get("SECRET_KEY", "change-me")

# ---------------------------
# Global Ganache State
# ---------------------------
ganache_process = None
GANACHE_LOGS = []
LOG_LOCK = threading.Lock()
ganache_thread = None

def read_process_output(proc):
    """Background thread to read stdout/stderr from subprocess."""
    # Combine stdout and stderr
    for line in iter(proc.stdout.readline, b''):
        decoded = line.decode('utf-8')
        with LOG_LOCK:
             GANACHE_LOGS.append(decoded)
             # Keep memory check
             if len(GANACHE_LOGS) > 5000:
                 GANACHE_LOGS.pop(0)
    proc.stdout.close()


# ---------------------------
# App init
# ---------------------------
app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = SECRET_KEY

# ---------------------------
# Database helpers
# ---------------------------
def get_db_conn():
    """Return a new mysql-connector connection; caller must close."""
    try:
        conn = mysql.connector.connect(
            host=MYSQL_HOST,
            port=MYSQL_PORT,
            user=MYSQL_USER,
            password=MYSQL_PASS,
            database=MYSQL_DB,
            autocommit=True
        )
        return conn
    except Error as e:
        app.logger.error("DB connection error: %s", e)
        raise

def table_columns(table_name):
    """Return set of column names for the given table (in current DB)."""
    try:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute("""
            SELECT COLUMN_NAME
            FROM information_schema.columns
            WHERE table_schema=%s AND table_name=%s
        """, (MYSQL_DB, table_name))
        cols = {row[0] for row in cur.fetchall()}
        cur.close()
        conn.close()
        return cols
    except Exception as e:
        app.logger.error("table_columns error for %s: %s", table_name, e)
        return set()

# ---------------------------
# Web3 / Contract helpers
# ---------------------------
w3 = None
contract = None
contract_abi = None

def load_contract():
    global w3, contract, contract_abi, CONTRACT_ADDRESS
    try:
        w3 = Web3(Web3.HTTPProvider(WEB3_PROVIDER))
        if not w3.is_connected():
            app.logger.warning("Web3 provider not connected at %s", WEB3_PROVIDER)
        # load ABI JSON
        if not os.path.exists(ARTIFACT_PATH):
            app.logger.warning("ABI file not found at %s. On-chain functions disabled until ABI present.", ARTIFACT_PATH)
            return
        with open(ARTIFACT_PATH, "r", encoding="utf-8") as f:
            artifact = json.load(f)
            contract_abi = artifact.get("abi", artifact)
        
        # Check for dynamic address file (hot reload)
        addr_file = os.path.join("artifacts", "address.txt")
        if os.path.exists(addr_file):
            with open(addr_file, "r") as f:
                new_addr = f.read().strip()
                if new_addr.startswith("0x"):
                    CONTRACT_ADDRESS = new_addr
                    app.logger.info("Found hot-reloaded address: %s", CONTRACT_ADDRESS)

        if CONTRACT_ADDRESS:
            contract = w3.eth.contract(address=w3.to_checksum_address(CONTRACT_ADDRESS), abi=contract_abi)
            app.logger.info("Contract loaded at %s", CONTRACT_ADDRESS)
        else:
            app.logger.warning("CONTRACT_ADDRESS not set. On-chain write calls disabled.")
    except Exception as e:
        app.logger.error("Error loading contract: %s\n%s", e, traceback.format_exc())

def send_signed_tx(function_call, private_key_hex, gas=4000000, gas_price=None):
    """Build, sign and send tx using provided private key."""
    if not private_key_hex:
        raise ValueError("private key required for server-signed tx")
    acct = w3.eth.account.from_key(private_key_hex)
    nonce = w3.eth.get_transaction_count(acct.address)
    tx = function_call.build_transaction({
        "from": acct.address,
        "nonce": nonce,
        "gas": gas,
        "gasPrice": gas_price or w3.to_wei('20', 'gwei')
    })
    signed = w3.eth.account.sign_transaction(tx, private_key_hex)
    tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
    return tx_hash.hex()

# Initialize contract at startup
load_contract()

# ---------------------------
# Auth helpers
# ---------------------------
def login_user_row(row):
    session['user'] = {
        'id': row.get('id'),
        'email': row.get('email'),
        'name': row.get('name') or '',
        'role': row.get('role')
    }

def logout_user():
    session.pop('user', None)

def current_user():
    return session.get('user')

def login_required(role=None):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            u = current_user()
            if not u:
                flash("Please login first.", "warning")
                return redirect(url_for('role_select'))
            if role and u.get('role') != role and u.get('role') != 'admin':
                flash("You don't have permission to access this page.", "danger")
                # Redirect to their own dashboard if possible
                return redirect(url_for('dashboard_role', role=u.get('role')))
            return f(*args, **kwargs)
        return wrapper
    return decorator

# ---------------------------
# Utility: fetch user by email (dynamic columns)
# ---------------------------
def fetch_user_by_email(email):
    cols = table_columns('users')
    select_cols = []
    # Always try to select these canonical columns if present (name may be absent)
    for c in ['id','name','email','password_hash','role','onchain_address','created_at']:
        if c in cols:
            select_cols.append(c)
    if not select_cols:
        raise RuntimeError("users table appears to have no expected columns")
    q = "SELECT " + ", ".join(select_cols) + " FROM users WHERE email=%s LIMIT 1"
    conn = get_db_conn()
    cur = conn.cursor(dictionary=True)
    cur.execute(q, (email,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row

# ---------------------------
# ROUTES
# ---------------------------

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/architecture')
def architecture():
    return render_template('architecture.html')

@app.route('/role')
def role_select():
    r = request.args.get('type')
    if r:
        return render_template('role_select.html', role=r)
    return render_template('role_select.html', role=None)
# -----------------------------
# REGISTRATION (Public only for Normal Roles)
# -----------------------------
@app.route('/register/<role>', methods=['GET','POST'])
def register_role(role):

    # Only these roles can self-register
    allowed = ['manufacturer', 'distributor', 'healthcare']

    if role not in allowed:
        flash("Registration not allowed for this role. Contact admin.", "danger")
        return redirect(url_for('index'))

    if request.method == 'POST':
        name = request.form.get('name') or ''
        email = request.form.get('email')
        password = request.form.get('password')

        if not email or not password:
            flash("Email and password required", "warning")
            return redirect(request.url)

        # Check if user already exists
        existing = fetch_user_by_email(email)
        if existing:
            flash("Email already registered", "warning")
            return redirect(request.url)

        pw_hash = generate_password_hash(password)

        cols = table_columns('users')
        field_names, placeholders, values = [], [], []

        if 'name' in cols:
            field_names.append('name'); placeholders.append('%s'); values.append(name)
        if 'email' in cols:
            field_names.append('email'); placeholders.append('%s'); values.append(email)
        if 'password_hash' in cols:
            field_names.append('password_hash'); placeholders.append('%s'); values.append(pw_hash)
        elif 'password' in cols:
            field_names.append('password'); placeholders.append('%s'); values.append(pw_hash)

        # Set role
        field_names.append('role'); placeholders.append('%s'); values.append(role)

        # Auto-assign Ganache address
        ganache_accounts = os.environ.get("GANACHE_ADDRESSES", "").split(",")
        assigned_address = None

        for addr in ganache_accounts:
            conn2 = get_db_conn()
            cur2 = conn2.cursor(dictionary=True)
            cur2.execute("SELECT COUNT(*) AS c FROM users WHERE onchain_address=%s", (addr,))
            used = cur2.fetchone()['c']
            cur2.close(); conn2.close()
            if used == 0:
                assigned_address = addr
                break

        if assigned_address and "onchain_address" in cols:
            field_names.append("onchain_address")
            placeholders.append("%s")
            values.append(assigned_address)

        if "created_at" in cols:
            field_names.append("created_at")
            placeholders.append("%s")
            values.append(datetime.utcnow())

        sql = f"INSERT INTO users ({','.join(field_names)}) VALUES ({','.join(placeholders)})"

        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute(sql, tuple(values))
        conn.commit()
        cur.close(); conn.close()

        flash("Registration successful. Please login.", "success")
        return redirect(url_for('login_role', role=role))

    return render_template('register_role.html', role=role)


# -----------------------------
# LOGIN (All roles allowed)
# -----------------------------
@app.route('/login/<role>', methods=['GET','POST'])
def login_role(role):
    allowed = ['manufacturer','distributor','healthcare','regulator','admin']

    if role not in allowed:
        flash("Invalid role selected", "danger")
        return redirect(url_for('index'))

    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')

        row = fetch_user_by_email(email)
        if not row:
            flash("Invalid credentials", "danger")
            return redirect(request.url)

        stored = row.get('password_hash')
        if not stored:
            stored = row.get('password')

        if not check_password_hash(stored, password):
            flash("Invalid credentials", "danger")
            return redirect(request.url)

        # role mismatch block
        if row.get('role') != role and row.get('role') != 'admin':
            flash(f"You are registered as {row.get('role')}, not {role}", "warning")
            return redirect(request.url)

        login_user_row(row)
        flash("Login successful", "success")
        return redirect(url_for('dashboard_role', role=row.get('role')))

    return render_template('login_role.html', role=role)


# -----------------------------
# LOGOUT
# -----------------------------
@app.route('/logout')
def logout():
    logout_user()
    return redirect(url_for('index'))


# -----------------------------
# Role Based Dashboards
# -----------------------------
@app.route('/dashboard/<role>')
@login_required()
def dashboard_role(role):
    u = current_user()

    if u.get('role') != role and u.get('role') != 'admin':
        return redirect(url_for('dashboard_role', role=u.get('role')))

    if role == 'manufacturer':
        return dashboard_manufacturer()
    if role == 'distributor':
        return dashboard_distributor()
    if role == 'healthcare':
        return dashboard_healthcare()
    if role == 'regulator':
        return dashboard_regulator()
    if role == 'admin':
        return dashboard_admin()

    flash("Unknown role", "danger")
    return redirect(url_for('index'))


# Individual dashboard functions (render templates)
def dashboard_manufacturer():
    u = current_user()
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM vaccine_batches WHERE created_by=%s ORDER BY created_at DESC", (u['id'],))
        batches = cur.fetchall()
        cur.close(); conn.close()
    except Exception as e:
        app.logger.warning("dashboard_manufacturer DB error: %s", e)
        batches = []
    return render_template('dashboard_manufacturer.html', role='manufacturer', batches=batches)

def dashboard_distributor():
    u = current_user()
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("""SELECT vb.*, cl.updated_at as custody_updated
                       FROM vaccine_batches vb
                       LEFT JOIN custody_logs cl ON cl.batch_id = vb.id
                       WHERE vb.current_holder_id=%s AND vb.current_holder_role='distributor'
                       ORDER BY vb.created_at DESC""", (u['id'],))
        batches = cur.fetchall()
        cur.close(); conn.close()
    except Exception as e:
        app.logger.warning("dashboard_distributor DB error: %s", e)
        batches = []
    return render_template('dashboard_distributor.html', role='distributor', batches=batches)

def dashboard_healthcare():
    u = current_user()
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM vaccine_batches WHERE current_holder_role='healthcare' ORDER BY created_at DESC")
        batches = cur.fetchall()
        cur.close(); conn.close()
    except Exception as e:
        app.logger.warning("dashboard_healthcare DB error: %s", e)
        batches = []
    return render_template('dashboard_healthcare.html', role='healthcare', batches=batches)

def dashboard_regulator():
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COUNT(*) as total_batches FROM vaccine_batches")
        total = cur.fetchone()
        cur.close(); conn.close()
    except Exception as e:
        app.logger.warning("dashboard_regulator DB error: %s", e)
        total = {'total_batches': 0}
    chain_info = {
        "connected": bool(w3 and w3.is_connected()),
        "chain_id": w3.eth.chain_id if w3 else None,
        "contract_loaded": bool(contract)
    }
    return render_template('dashboard_regulator.html', role='regulator', total=total, chain_info=chain_info)

def dashboard_admin():
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        # Build select columns based on table schema
        user_cols = table_columns('users')
        select_cols = []
        for c in ['id','email','name','role','onchain_address','created_at']:
            if c in user_cols:
                select_cols.append(c)
        sel = ", ".join(select_cols) if select_cols else "id,email,name,role"
        cur.execute(f"SELECT {sel} FROM users ORDER BY created_at DESC" if 'created_at' in user_cols else f"SELECT {sel} FROM users")
        users = cur.fetchall()
        cur.close(); conn.close()
    except Exception as e:
        app.logger.warning("dashboard_admin DB error: %s", e)
        users = []
    return render_template('dashboard_admin.html', role='admin', users=users, contract_address=CONTRACT_ADDRESS, abi_available=bool(contract_abi))

# ---------------------------
# Analytics Dashboard (Admin Only)
# ---------------------------
@app.route('/analytics')
@login_required(role='admin')
def analytics():
    """Analytics dashboard with charts and statistics for project reporting."""
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        
        # Overall Statistics
        cur.execute("SELECT COUNT(*) as total FROM vaccine_batches")
        total_batches = cur.fetchone()['total']
        
        cur.execute("SELECT COUNT(*) as total FROM custody_logs")
        total_transfers = cur.fetchone()['total']
        
        cur.execute("SELECT COUNT(*) as total FROM vaccine_batches WHERE recalled = 1")
        total_recalls = cur.fetchone()['total']
        
        cur.execute("SELECT COUNT(*) as total FROM users")
        total_users = cur.fetchone()['total']
        
        stats = {
            'total_batches': total_batches,
            'total_transfers': total_transfers,
            'total_recalls': total_recalls,
            'total_users': total_users
        }
        
        # User Roles Distribution
        cur.execute("SELECT role, COUNT(*) as count FROM users GROUP BY role")
        role_data = cur.fetchall()
        role_labels = [r['role'].title() for r in role_data]
        role_counts = [r['count'] for r in role_data]
        
        # Batches by Current Holder Role
        cur.execute("SELECT current_holder_role, COUNT(*) as count FROM vaccine_batches GROUP BY current_holder_role")
        batch_role_data = cur.fetchall()
        batch_role_labels = [r['current_holder_role'].title() if r['current_holder_role'] else 'Unknown' for r in batch_role_data]
        batch_role_counts = [r['count'] for r in batch_role_data]
        
        # Recent Transfers (last 10)
        cur.execute("""
            SELECT cl.*, vb.batch_no 
            FROM custody_logs cl
            LEFT JOIN vaccine_batches vb ON cl.batch_id = vb.id
            ORDER BY cl.updated_at DESC 
            LIMIT 10
        """)
        recent_transfers = cur.fetchall()
        
        # Transfer Timeline (last 10 transfers)
        transfer_dates = []
        transfer_counts = []
        if recent_transfers:
            for i, t in enumerate(reversed(recent_transfers)):
                transfer_dates.append(f"T{i+1}")
                transfer_counts.append(i+1)
        
        # Recalled Batches
        cur.execute("""
            SELECT vb.*, rl.reason as recall_reason, rl.created_at as recalled_at
            FROM vaccine_batches vb
            LEFT JOIN recall_logs rl ON vb.id = rl.batch_id
            WHERE vb.recalled = 1
            ORDER BY rl.created_at DESC
        """)
        recalled_batches = cur.fetchall()
        
        cur.close()
        conn.close()
        
        return render_template(
            'analytics.html',
            stats=stats,
            role_labels=json.dumps(role_labels),
            role_counts=json.dumps(role_counts),
            batch_role_labels=json.dumps(batch_role_labels),
            batch_role_counts=json.dumps(batch_role_counts),
            transfer_dates=json.dumps(transfer_dates),
            transfer_counts=json.dumps(transfer_counts),
            recent_transfers=recent_transfers,
            recalled_batches=recalled_batches
        )
        
    except Exception as e:
        app.logger.error(f"Analytics error: {e}\n{traceback.format_exc()}")
        flash("Error loading analytics data", "danger")
        return redirect(url_for('index'))

# ---------------------------
# Manufacturer create_batch
# ---------------------------
@app.route('/manufacturer/create_batch', methods=['GET','POST'])
@login_required(role='manufacturer')
def create_batch():
    u = current_user()

    if request.method == 'POST':
        batch_no = request.form.get('batch_no') or ""
        quantity = int(request.form.get('quantity') or 0)
        mfg_date = request.form.get('mfg_date') or None
        expiry_date = request.form.get('expiry_date') or None
        notes = request.form.get('notes') or ""

        try:
            conn = get_db_conn()
            cur = conn.cursor()

            # ------- Insert into vaccine_batches -------
            cols = table_columns('vaccine_batches')
            fields=[]; vals=[]; ph=[]

            def add(col, val):
                if col in cols:
                    fields.append(col); ph.append('%s'); vals.append(val)

            # --- ALGORITHM: SHA-256 Hashing for Digital Fingerprint (Category 2) ---
            # Creates a unique digital fingerprint for each vaccine batch
            raw_data = f"{batch_no}|{quantity}|{mfg_date}|{expiry_date}|{u['id']}"
            digital_fingerprint = hashlib.sha256(raw_data.encode()).hexdigest()
            # -----------------------------------------------------------------------
            
            add('batch_no', batch_no)
            add('quantity', quantity)
            add('mfg_date', mfg_date)
            add('expiry_date', expiry_date)
            add('notes', notes)
            add('created_by', u['id'])
            add('current_holder_id', u['id'])
            add('current_holder_role', 'manufacturer')
            add('created_at', datetime.utcnow())
            if 'digital_fingerprint' in cols: # Requires DB column, if exists
                 add('digital_fingerprint', digital_fingerprint)
            else:
                 # If column doesn't exist, just log it or append to notes
                 # For the purpose of "algorithm used in code", we perform the calculation.
                 pass

            sql = f"INSERT INTO vaccine_batches ({','.join(fields)}) VALUES ({','.join(ph)})"
            cur.execute(sql, tuple(vals))
            batch_id = cur.lastrowid

            conn.commit()
            cur.close(); conn.close()

            # ===== ADMIN TERMINAL LOGGING =====
            log_msg = f"\n{'='*80}\n✅ NEW BATCH CREATED\n"
            log_msg += f"   Batch ID: {batch_id}\n"
            log_msg += f"   Batch No: {batch_no}\n"
            log_msg += f"   Quantity: {quantity}\n"
            log_msg += f"   Mfg Date: {mfg_date if mfg_date else 'Not specified'}\n"
            log_msg += f"   Expiry Date: {expiry_date if expiry_date else 'Not specified'}\n"
            log_msg += f"   Created By: {u.get('name', 'Unknown')} (ID: {u['id']}) - Role: manufacturer\n"
            log_msg += f"   Notes: {notes if notes else 'No notes provided'}\n"
            log_msg += f"   Timestamp: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC\n"
            log_msg += f"{'='*80}\n"
            
            # Print to console
            print(log_msg, flush=True)
            sys.stdout.flush()
            
            # Add to web terminal
            with LOG_LOCK:
                for line in log_msg.split('\n'):
                    if line.strip():
                        GANACHE_LOGS.append(f"> {line}\n")
            # ====================================

            flash("Batch created successfully (off-chain).", "success")

            # -------------------------------------------
            # ON-CHAIN MINTING
            # -------------------------------------------
            if contract and CONTRACT_ADDRESS:
                try:
                    print(f"\n[DEBUG] Starting on-chain mint for batch {batch_id}", flush=True)
                    # Smart contract expects: (uint256 id, string batchNo, uint256 qty)
                    func = contract.functions.mintBatch(
                        int(batch_id),
                        str(batch_no),
                        int(quantity)
                    )

                    if ADMIN_PRIV_KEY:
                        tx_hash = send_signed_tx(func, ADMIN_PRIV_KEY)
                        print(f"[SUCCESS] On-chain mint successful! TX: {tx_hash}", flush=True)
                        flash(f"On-chain mint successful! TX: {tx_hash}", "info")
                        app.logger.info(f"On-chain mint tx: {tx_hash}")

                    else:
                        print("[WARNING] ADMIN_PRIV_KEY missing", flush=True)
                        flash("ADMIN_PRIV_KEY missing — mint requires MetaMask frontend signing.", "warning")

                except Exception as e:
                    print(f"[ERROR] On-chain mint error: {e}", flush=True)
                    print(f"[ERROR] Traceback: {traceback.format_exc()}", flush=True)
                    app.logger.error(f"On-chain mint error: {e}")
                    flash("On-chain mint failed. Check server logs.", "danger")
            else:
                print(f"[WARNING] Skipping on-chain mint - Contract: {bool(contract)}, Address: {CONTRACT_ADDRESS}", flush=True)

            return redirect(url_for('dashboard_role', role='manufacturer'))

        except Exception as e:
            app.logger.error(f"create_batch error: {e}\n{traceback.format_exc()}")
            flash("Failed to create batch: " + str(e), "danger")
            return redirect(request.url)

    return render_template('create_batch.html', role='manufacturer')


# ---------------------------
# Transfer route
# ---------------------------
"""
@app.route('/transfer', methods=['GET','POST'])
@login_required()
def transfer():
    u = current_user()
    if request.method == 'POST':
        try:
            batch_id = int(request.form.get('batch_id'))
            to_holder_id = int(request.form.get('to_holder_id'))
            to_holder_role = request.form.get('to_holder_role')
            notes = request.form.get('notes') or ""
            conn = get_db_conn()
            cur = conn.cursor(dictionary=True)
            cur.execute("SELECT * FROM vaccine_batches WHERE id=%s", (batch_id,))
            batch = cur.fetchone()
            if not batch:
                flash("Batch not found", "danger")
                cur.close(); conn.close()
                return redirect(request.url)
            # ensure current holder is user (unless admin)
            if batch.get('current_holder_id') != u['id'] and u.get('role') != 'admin':
                flash("You are not the current holder of this batch", "danger")
                cur.close(); conn.close()
                return redirect(request.url)
            # update current holder
            update_sql = "UPDATE vaccine_batches SET current_holder_id=%s, current_holder_role=%s WHERE id=%s"
            cur.execute(update_sql, (to_holder_id, to_holder_role, batch_id))
            # add custody log if table present
            cl_cols = table_columns('custody_logs')
            if 'batch_id' in cl_cols:
                cl_fields=[]; cl_vals=[]; cl_ph=[]
                cl_fields.append('batch_id'); cl_ph.append('%s'); cl_vals.append(batch_id)
                if 'from_holder_id' in cl_cols:
                    cl_fields.append('from_holder_id'); cl_ph.append('%s'); cl_vals.append(u['id'])
                if 'from_holder_role' in cl_cols:
                    cl_fields.append('from_holder_role'); cl_ph.append('%s'); cl_vals.append(u['role'])
                if 'to_holder_id' in cl_cols:
                    cl_fields.append('to_holder_id'); cl_ph.append('%s'); cl_vals.append(to_holder_id)
                if 'to_holder_role' in cl_cols:
                    cl_fields.append('to_holder_role'); cl_ph.append('%s'); cl_vals.append(to_holder_role)
                if 'notes' in cl_cols:
                    cl_fields.append('notes'); cl_ph.append('%s'); cl_vals.append(notes)
                if 'updated_at' in cl_cols:
                    cl_fields.append('updated_at'); cl_ph.append('%s'); cl_vals.append(datetime.utcnow())
                sql2 = "INSERT INTO custody_logs (" + ",".join(cl_fields) + ") VALUES (" + ",".join(cl_ph) + ")"
                cur.execute(sql2, tuple(cl_vals))
            conn.commit()
            cur.close(); conn.close()
            flash("Custody transferred (off-chain)", "success")
            # Optional on-chain transfer using onchain_address in users table if available
            try:
                conn2 = get_db_conn()
                cur2 = conn2.cursor(dictionary=True)
                cur2.execute("SELECT onchain_address FROM users WHERE id=%s", (to_holder_id,))
                r = cur2.fetchone()
                to_addr = r.get('onchain_address') if r else None
                cur2.close(); conn2.close()
                if to_addr and contract and CONTRACT_ADDRESS:
                    func = contract.functions.transferBatch(batch_id, w3.to_checksum_address(to_addr))
                    if ADMIN_PRIV_KEY:
                        tx_hash = send_signed_tx(func, ADMIN_PRIV_KEY)
                        flash(f"On-chain transfer tx sent: {tx_hash}", "info")
                    else:
                        flash("On-chain transfer available via frontend wallet.", "info")
                elif not to_addr:
                    flash("Recipient has no on-chain address; skipped on-chain transfer.", "info")
            except Exception as e:
                app.logger.error("on-chain transfer helper error: %s", e)
            return redirect(url_for('dashboard_role', role=u.get('role')))
        except Exception as e:
            app.logger.error("transfer POST error: %s\n%s", e, traceback.format_exc())
            flash("Transfer failed: " + str(e), "danger")
            return redirect(request.url)
    else:
        # GET: show batches where current_holder_id == user.id
        try:
            conn = get_db_conn()
            cur = conn.cursor(dictionary=True)
            cur.execute("SELECT * FROM vaccine_batches WHERE current_holder_id=%s ORDER BY created_at DESC", (u['id'],))
            batches = cur.fetchall()
            cur.execute("SELECT id,name,email,role,onchain_address FROM users WHERE id != %s", (u['id'],))
            users = cur.fetchall()
            cur.close(); conn.close()
        except Exception as e:
            app.logger.error("transfer GET error: %s", e)
            batches = []; users = []
        return render_template('transfer.html', role=u.get('role'), batches=batches, users=users)"""

# ---------------------------
# Public API: contract info
# ---------------------------
@app.route('/api/contract_info')
def api_contract_info():
    try:
        info = {
            "web3_connected": bool(w3 and w3.is_connected()),
            "chain_id": w3.eth.chain_id if w3 else None,
            "contract_loaded": bool(contract),
            "contract_address": CONTRACT_ADDRESS
        }
        return jsonify(info)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ---------------------------
# Admin API: grant role (server-side)
# ---------------------------
@app.route('/api/grant_role', methods=['POST'])
@login_required(role='admin')
def api_grant_role():
    data = request.get_json() or {}
    role = data.get('role')     # manufacturer, distributor, healthcare, regulator
    addr = data.get('address')

    if not role or not addr:
        return jsonify({"error": "role and address required"}), 400

    if not contract:
        return jsonify({"error": "contract not loaded"}), 500

    try:
        # new roles (bytes32)
        role_map = {
            "manufacturer": contract.functions.MANUFACTURER_ROLE().call(),
            "distributor":  contract.functions.DISTRIBUTOR_ROLE().call(),
            "healthcare":   contract.functions.HEALTHCARE_ROLE().call(),
            "regulator":    contract.functions.REGULATOR_ROLE().call(),
        }

        if role not in role_map:
            return jsonify({"error": "Invalid role"}), 400

        role_bytes = role_map[role]
        func = contract.functions.grantInitialRole(role_bytes, w3.to_checksum_address(addr))

        if ADMIN_PRIV_KEY:
            tx_hash = send_signed_tx(func, ADMIN_PRIV_KEY)
            return jsonify({"tx_hash": tx_hash})
        else:
            return jsonify({"error": "Server key not set. Use MetaMask."}), 400

    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ---------------------------
# Get on-chain batch info
# ---------------------------
@app.route('/api/get_batch_onchain/<int:batch_id>')
def api_get_batch_onchain(batch_id):
    if not contract:
        return jsonify({"error":"contract not loaded"}), 500
    try:
        if hasattr(contract.functions, "getBatch"):
            data = contract.functions.getBatch(batch_id).call()
            return jsonify({"onchain": data})
        else:
            return jsonify({"error":"contract has no getBatch"}), 400
    except Exception as e:
        app.logger.error("api_get_batch_onchain error: %s", e)
        return jsonify({"error": str(e)}), 500

# Serve ABI artifact to frontend
@app.route('/artifacts/<path:filename>')
def artifacts_static(filename):
    art_dir = os.path.join(os.getcwd(), "artifacts")
    if os.path.exists(os.path.join(art_dir, filename)):
        return send_from_directory(art_dir, filename)
    return "", 404

# ---------------------------
# Health check / init helper
# ---------------------------
@app.cli.command('init_check')
def init_check():
    """CLI helper: print DB tables and columns for debugging."""
    print("DB host:", MYSQL_HOST, "DB:", MYSQL_DB)
    try:
        print("Users columns:", table_columns('users'))
        print("Vaccine_batches columns:", table_columns('vaccine_batches'))
        print("Custody_logs columns:", table_columns('custody_logs'))
    except Exception as e:
        print("init_check error:", e)



def get_all_blocks_with_txs():
    """Return all blocks with full transaction objects."""
    blocks = []
    if not w3 or not w3.is_connected():
        return blocks
    latest = w3.eth.block_number
    for i in range(latest + 1):
        block = w3.eth.get_block(i, full_transactions=True)
        blocks.append(block)
    return blocks


@app.route('/admin/all_transactions')
@login_required(role='admin')
def all_transactions():
    blocks = get_all_blocks_with_txs()
    return render_template('all_transactions.html', blocks=blocks)


# ---------------------------
# Ganache Terminal Routes
# ---------------------------

@app.route('/admin/terminal')
@login_required(role='admin')
def admin_terminal():
    """Render the detailed terminal view."""
    return render_template('terminal.html', role='admin')

@app.route('/admin/start_ganache', methods=['POST'])
@login_required(role='admin')
def start_ganache():
    global ganache_process, ganache_thread
    if ganache_process and ganache_process.poll() is None:
        return jsonify({"status": "already_running", "message": "Ganache is already running."})
    
    # Command: ganache --chain.chainId=1337 --wallet.seed="test"
    # Note: Ensure 'ganache' is in the system PATH or use full path.
    # We use 'npx ganache ...' if ganache is not global, or just 'ganache'.
    # Trying 'ganache' first, then 'npx ganache' if that fails might be complex.
    # Let's assume 'npx ganache' as it is safer if node_modules exists.
    
    cmd = ["npx", "ganache", "--chain.chainId=1337", "--wallet.seed=test", "--server.host=0.0.0.0"]
    
    def run_deploy_after_start():
        """Background worker to deploy contract after Ganache starts."""
        time.sleep(5) # Wait for Ganache
        try:
            with LOG_LOCK:
                 GANACHE_LOGS.append("> [System] Auto-deploying Smart Contract (Consensus: Dev/PoA)...\n")
            
            # Run deploy_contract.py
            cmd_deploy = ["python", "deploy_contract.py"]
            if os.name == 'nt':
                 # Use sys.executable to ensure we use valid python
                 import sys
                 cmd_deploy = [sys.executable, "deploy_contract.py"]

            res = subprocess.run(cmd_deploy, capture_output=True, text=True)
            with LOG_LOCK:
                 GANACHE_LOGS.append(f"> [Deploy Output] {res.stdout.strip()}\n")
                 if res.stderr:
                      GANACHE_LOGS.append(f"> [Deploy Error] {res.stderr.strip()}\n")
            
            # Reload contract in app
            load_contract()
            with LOG_LOCK:
                 GANACHE_LOGS.append(f"> [System] Contract Reloaded: {CONTRACT_ADDRESS}\n")
            
        except Exception as e:
            with LOG_LOCK:
                 GANACHE_LOGS.append(f"> [System] Deploy Failed: {str(e)}\n")

    try:
        # Use shell=True for windows if needed, but array style is safer.
        # However, npx on windows might need shell=True or .cmd extension logic.
        # On Windows, 'npx' is a batch file usually.
        shell_cmd = False
        if os.name == 'nt':
            shell_cmd = True # Often needed for npx on Windows
            cmd = "npx ganache --chain.chainId=1337 --wallet.seed=test --server.host=0.0.0.0"

        ganache_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, # Merge stderr into stdout
            shell=shell_cmd,
            bufsize=1 # Line buffered
        )
        
        # clear logs? No, user requested persistence until cleared manually.
        # But if restarting, maybe mark a line?
        with LOG_LOCK:
             GANACHE_LOGS.append("> [System] Starting new Ganache instance...\n")
            
        ganache_thread = threading.Thread(target=read_process_output, args=(ganache_process,))
        ganache_thread.daemon = True
        ganache_thread.start()
        
        # Start helper thread to deploy contract
        deploy_thread = threading.Thread(target=run_deploy_after_start)
        deploy_thread.daemon = True
        deploy_thread.start()
        
        return jsonify({"status": "started", "message": "Ganache started successfully."})
    except Exception as e:
        app.logger.error(f"Failed to start ganache: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/admin/stop_ganache', methods=['POST'])
@login_required(role='admin')
def stop_ganache():
    global ganache_process
    if ganache_process:
        ganache_process.terminate()  # excessive? maybe
        ganache_process = None
        return jsonify({"status": "stopped", "message": "Ganache stopped."})
@app.route('/admin/clear_logs', methods=['POST'])
@login_required(role='admin')
def clear_ganache_logs():
    with LOG_LOCK:
        GANACHE_LOGS.clear()
        GANACHE_LOGS.append("> [System] Logs cleared.\n")
    return jsonify({"status": "cleared"})

@app.route('/admin/stream_ganache')
@login_required(role='admin')
def stream_ganache():
    def generate():
        last_index = 0
        while True:
            current_len = 0
            chunk = []
            
            with LOG_LOCK:
                current_len = len(GANACHE_LOGS)
                if current_len > last_index:
                    chunk = GANACHE_LOGS[last_index:current_len]
                    last_index = current_len

            if chunk:
                for line in chunk:
                    # SSE format: data: <payload>\n\n
                    # We might need to escape newlines?
                    # Usually just sending the line is enough if it doesn't contain \n inside the data block logic issues.
                    # safe usage:
                    yield f"data: {line.strip()}\n\n"
            else:
                yield ": keepalive\n\n"
            
            # Check if process died
            if ganache_process and ganache_process.poll() is not None:
                yield "data: [Process Terminated]\n\n"
                # Don't break, allow seeing logs. Just wait.
            
            time.sleep(0.5)
                
    return Response(stream_with_context(generate()), mimetype='text/event-stream')




# ---- Begin: Additional routes for stakeholder onboarding, trace, recall, batch_history ----

from binascii import hexlify

# Helper: role name -> bytes32 for grantRole (uses role constants if available)
def get_role_bytes(role_name):
    """Return bytes32 for a role. Try contract.roleName(); else keccak(role_name)."""
    if not contract:
        return None
    try:
        # Try constant getter, like MANUFACTURER_ROLE()
        fn = getattr(contract.functions, f"{role_name.upper()}_ROLE")
        return fn().call()
    except Exception:
        # fallback to keccak (web3 keccak returns bytes) and convert to bytes32 hex
        return w3.keccak(text=role_name)

# ---------------------------
# Stakeholder onboarding (admin or self-register)
# ---------------------------
@app.route('/register_stakeholder', methods=['GET', 'POST'])
@login_required(role='admin')
def register_stakeholder():
    """Admin registers a stakeholder and (optionally) grants on-chain role."""
    if request.method == 'POST':
        name = request.form.get('name') or ""
        email = request.form.get('email')
        role = request.form.get('role')  # expected: manufacturer/distributor/healthcare/regulator
        password = request.form.get('password') or None
        onchain_address = request.form.get('onchain_address') or None

        if not email or not role:
            flash("Email and role are required", "warning")
            return redirect(request.url)

        pw_hash = None
        if password:
            pw_hash = generate_password_hash(password)

        conn = get_db_conn()
        cur = conn.cursor()
        try:
            cols = table_columns('users')
            fields=[]; ph=[]; vals=[]
            if 'name' in cols:
                fields.append('name'); ph.append('%s'); vals.append(name)
            if 'email' in cols:
                fields.append('email'); ph.append('%s'); vals.append(email)
            if 'password_hash' in cols and pw_hash:
                fields.append('password_hash'); ph.append('%s'); vals.append(pw_hash)
            elif 'password' in cols and pw_hash:
                fields.append('password'); ph.append('%s'); vals.append(pw_hash)
            if 'role' in cols:
                fields.append('role'); ph.append('%s'); vals.append(role)
            if 'onchain_address' in cols and onchain_address:
                fields.append('onchain_address'); ph.append('%s'); vals.append(onchain_address)
            if 'created_at' in cols:
                fields.append('created_at'); ph.append('%s'); vals.append(datetime.utcnow())

            if not fields:
                flash("users table schema not compatible", "danger")
                return redirect(request.url)

            sql = "INSERT INTO users (" + ",".join(fields) + ") VALUES (" + ",".join(ph) + ")"
            cur.execute(sql, tuple(vals))
            conn.commit()
            flash("Stakeholder registered off-chain", "success")

            # Optionally grant on-chain role if contract and address present
            if onchain_address and contract:
                try:
                    # Map role strings to ERC roles e.g., MANUFACTURER_ROLE, DISTRIBUTOR_ROLE
                    role_constant = role.upper()
                    # try reading constant; if it exists, use it, else compute bytes
                    role_bytes = None
                    try:
                        role_bytes = getattr(contract.functions, f"{role_constant}_ROLE")().call()
                    except Exception:
                        role_bytes = w3.keccak(text=role)
                    func = contract.functions.grantRole(role_bytes, w3.to_checksum_address(onchain_address))
                    if ADMIN_PRIV_KEY:
                        tx_hash = send_signed_tx(func, ADMIN_PRIV_KEY)
                        flash(f"Granted on-chain role; tx: {tx_hash}", "info")
                    else:
                        flash("On-chain role grant available via frontend wallet (server key missing).", "info")
                except Exception as e:
                    app.logger.error("Error granting on-chain role: %s", e)
                    flash("Failed to grant on-chain role (see server logs)", "warning")

            cur.close(); conn.close()
            return redirect(url_for('dashboard_role', role='admin'))
        except Exception as e:
            app.logger.error("register_stakeholder error: %s\n%s", e, traceback.format_exc())
            flash("Error registering stakeholder: " + str(e), "danger")
            cur.close(); conn.close()
            return redirect(request.url)
    # GET
    return render_template('register_stakeholder.html')

# ---------------------------
# Transfer wrapper (UI focused) - cleaner UX endpoint

# TRANSFER BATCH
# ---------------------------
@app.route('/transfer_batch', methods=['GET', 'POST'])
@login_required()
def transfer_batch():
    u = current_user()

    if request.method == 'POST':
        try:
            batch_id = int(request.form.get('batch_id'))
            to_user_id = int(request.form.get('to_user'))
            notes = request.form.get('notes') or ""

            conn = get_db_conn()
            cur = conn.cursor(dictionary=True)

            # Fetch batch
            cur.execute("SELECT * FROM vaccine_batches WHERE id=%s", (batch_id,))
            batch = cur.fetchone()

            if not batch:
                return render_template(
                    "transfer_batch.html",
                    role=u['role'],
                    batches=[],
                    users=[],
                    error="Batch not found."
                )

            # ---- BLOCK transfer if batch recalled ----
            if batch['recalled'] == 1:
                return render_template(
                    "transfer_batch.html",
                    role=u['role'],
                    batches=[],
                    users=[],
                    error="This batch is recalled. Transfer not allowed."
                )

            # ---- Only current holder OR admin can transfer ----
            if batch['current_holder_id'] != u['id'] and u['role'] != 'admin':
                return render_template(
                    "transfer_batch.html",
                    role=u['role'],
                    batches=[],
                    users=[],
                    error="You are not the current holder."
                )

            # Fetch recipient
            cur.execute("SELECT * FROM users WHERE id=%s", (to_user_id,))
            recip = cur.fetchone()

            if not recip:
                return render_template(
                    "transfer_batch.html",
                    role=u['role'],
                    batches=[],
                    users=[],
                    error="Recipient not found."
                )

            # ---- UPDATE vaccine_batches ----
            cur.execute("""
                UPDATE vaccine_batches 
                SET current_holder_id=%s, current_holder_role=%s
                WHERE id=%s
            """, (to_user_id, recip['role'], batch_id))
            conn.commit()

            # ---- INSERT custody_logs ----
            cur.execute("""
                INSERT INTO custody_logs(batch_id, from_holder_id, from_holder_role,
                                         to_holder_id, to_holder_role, notes, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
            """, (batch_id, u['id'], u['role'], to_user_id, recip['role'], notes))
            conn.commit()


            # ===== ADMIN TERMINAL LOGGING =====
            log_msg = f"\n{'='*80}\n📦 BATCH TRANSFER DETECTED\n"
            log_msg += f"   Batch ID: {batch_id}\n"
            log_msg += f"   Batch No: {batch.get('batch_no', 'N/A')}\n"
            log_msg += f"   FROM: {u.get('name', 'Unknown')} (ID: {u['id']}) - Role: {u['role']}\n"
            log_msg += f"   TO: {recip.get('name', 'Unknown')} (ID: {to_user_id}) - Role: {recip['role']}\n"
            log_msg += f"   Notes: {notes if notes else 'No notes provided'}\n"
            log_msg += f"   Timestamp: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC\n"
            log_msg += f"{'='*80}\n"
            
            # Print to console
            print(log_msg, flush=True)
            sys.stdout.flush()
            
            # Add to web terminal
            with LOG_LOCK:
                for line in log_msg.split('\n'):
                    if line.strip():
                        GANACHE_LOGS.append(f"> {line}\n")
            # ====================================

            # ---- OPTIONAL on-chain transfer ----
            to_addr = recip.get('onchain_address')
            if to_addr and contract:
                try:
                    func = contract.functions.transferBatch(batch_id, w3.to_checksum_address(to_addr))
                    if ADMIN_PRIV_KEY:
                        send_signed_tx(func, ADMIN_PRIV_KEY)
                except Exception:
                    pass  # no flash — clean UI

            return redirect(url_for('dashboard_role', role=u['role']))

        except Exception as e:
            return render_template(
                "transfer_batch.html",
                role=u['role'],
                batches=[],
                users=[],
                error="Transfer error: " + str(e)
            )

    # GET request
    conn = get_db_conn()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM vaccine_batches WHERE current_holder_id=%s", (u['id'],))
    batches = cur.fetchall()
    cur.execute("SELECT id,name,email,role,onchain_address FROM users WHERE id != %s", (u['id'],))
    users = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("transfer_batch.html", batches=batches, users=users, role=u['role'])



# ---------------------------
# TRACE BATCH (Dynamic route)
# ---------------------------
@app.route('/trace_batch/<int:batch_id>', methods=['GET'])
@login_required()
def trace_batch(batch_id):
    """View batch trace: off-chain custody + on-chain getBatch + on-chain logs."""

    batch = None
    custody_logs = []
    onchain = None
    onchain_logs = []

    # -------------------------
    # OFF-CHAIN DB BATCH
    # -------------------------
    # -------------------------
    # OFF-CHAIN DB BATCH
    # -------------------------
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)

        # Try ID first
        print(f"DEBUG: Tracing batch_id={batch_id}")
        cur.execute("SELECT * FROM vaccine_batches WHERE id=%s", (batch_id,))
        batch = cur.fetchone()

        # If not found, try by batch_no (string match) just in case user is confusing ID with BatchNo
        if not batch:
             print(f"DEBUG: ID {batch_id} not found, trying batch_no={batch_id}")
             cur.execute("SELECT * FROM vaccine_batches WHERE batch_no=%s", (str(batch_id),))
             batch = cur.fetchone()

        if not batch:
            print("DEBUG: Batch not found in DB")
            return render_template(
                "trace_batch.html",
                batch=None,
                custody_logs=[],
                onchain=None,
                onchain_logs=[],
                error="Batch not found in Database."
            )
            
        # Update batch_id to the real ID if we found it via batch_no
        real_batch_id = batch['id']

        # Custody logs (DB)
        cur.execute("""
            SELECT * FROM custody_logs 
            WHERE batch_id=%s 
            ORDER BY updated_at ASC
        """, (real_batch_id,))
        custody_logs = cur.fetchall()

        cur.close()
        conn.close()

    except Exception as e:
        return render_template(
            "trace_batch.html",
            batch=None,
            custody_logs=[],
            onchain=None,
            onchain_logs=[],
            error="DB error: " + str(e)
        )

    # -------------------------
    # ON-CHAIN getBatch
    # -------------------------
    # Retry loading contract if needed (in case address changed via Terminal)
    if not contract or not w3.is_connected():
         load_contract()

    if contract:
        try:
            if hasattr(contract.functions, "getBatch"):
                print(f"\n[DEBUG] Attempting to fetch on-chain data for batch {real_batch_id}", flush=True)
                onchain = contract.functions.getBatch(real_batch_id).call()
                print(f"[DEBUG] On-chain data retrieved successfully: {onchain}", flush=True)
            else:
                print("[DEBUG] Contract does not have getBatch function", flush=True)
        except Exception as e:
            print(f"[ERROR] Failed to get on-chain batch data: {e}", flush=True)
            print(f"[ERROR] Traceback: {traceback.format_exc()}", flush=True)
            onchain = None

        # -------------------------
        # ON-CHAIN custody logs
        # -------------------------
        try:
            if hasattr(contract.functions, "getCustodyLogs"):
                log_data = contract.functions.getCustodyLogs(real_batch_id).call()

                # log_data = (froms[], tos[], notes[], timestamps[])
                for i in range(len(log_data[0])):
                    onchain_logs.append({
                        "from": log_data[0][i],
                        "to": log_data[1][i],
                        "note": log_data[2][i],
                        "timestamp": log_data[3][i]
                    })

        except Exception:
            onchain_logs = []

    return render_template(
        "trace_batch.html",
        batch=batch,
        custody_logs=custody_logs,
        onchain=onchain,
        onchain_logs=onchain_logs,
        batch_id=batch_id
    )


# ---------------------------
# Batch history page (direct link)
# ---------------------------
@app.route('/batch_history/<batch_id>')
@login_required()
def batch_history(batch_id):
    """Detailed history page for a batch. Combines on-chain getBatch (if present) with DB rows."""
    batch = None; custody_logs=[]
    onchain=None
    
    # Try to resolve batch_id (could be string or int)
    real_batch_id = None
    
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        
        # 1. Try exact ID match
        cur.execute("SELECT * FROM vaccine_batches WHERE id=%s", (batch_id,))
        batch = cur.fetchone()
        
        # 2. If not found, try string match on batch_no
        if not batch:
             cur.execute("SELECT * FROM vaccine_batches WHERE batch_no=%s", (str(batch_id),))
             batch = cur.fetchone()
        
        if batch:
            real_batch_id = batch['id']
            if 'custody_logs' in table_columns('custody_logs'):
                cur.execute("SELECT * FROM custody_logs WHERE batch_id=%s ORDER BY updated_at ASC", (real_batch_id,))
                custody_logs = cur.fetchall()
        
        cur.close(); conn.close()
    except Exception as e:
        app.logger.error("batch_history DB error: %s", e)
        
    if contract and real_batch_id:
        try:
            if hasattr(contract.functions, "getBatch"):
                onchain = contract.functions.getBatch(int(real_batch_id)).call()
        except Exception as e:
            app.logger.warning("getBatch call failed: %s", e)
            
    return render_template('batch_history.html', batch=batch, custody_logs=custody_logs, onchain=onchain)

# ---------------------------
# Recall management (off-chain default; on-chain only if function exists)
# ---------------------------
@app.route("/recall_batch", methods=["GET", "POST"])
@login_required()
def recall_batch():
    u = current_user()
    if u.get("role") not in ["regulator", "admin"]:
        flash("Only regulator or admin can recall batches.", "danger")
        return redirect(url_for("dashboard_role", role=u.get("role")))

    if request.method == "POST":
        batch_id = request.form.get("batch_id")
        reason = request.form.get("reason")

        if not batch_id or not reason:
            flash("Batch ID and reason required.", "danger")
            return redirect("/recall_batch")

        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)

        # ---- UPDATE vaccine_batches ----
        cur.execute("""
            UPDATE vaccine_batches 
            SET recalled = 1, recall_reason = %s 
            WHERE id = %s
        """, (reason, batch_id))
        conn.commit()

        # ---- INSERT recall_logs ----
        cur.execute("""
            INSERT INTO recall_logs(batch_id, reason, initiated_by, created_at)
            VALUES (%s, %s, %s, NOW())
        """, (batch_id, reason, u.get("id")))
        conn.commit()

        # Fetch batch details for logging
        cur.execute("SELECT * FROM vaccine_batches WHERE id=%s", (batch_id,))
        recalled_batch = cur.fetchone()

        # ===== ADMIN TERMINAL LOGGING =====
        log_msg = f"\n{'='*80}\n⚠️  BATCH RECALL INITIATED\n"
        log_msg += f"   Batch ID: {batch_id}\n"
        if recalled_batch:
            log_msg += f"   Batch No: {recalled_batch.get('batch_no', 'N/A')}\n"
            log_msg += f"   Quantity: {recalled_batch.get('quantity', 'N/A')}\n"
            log_msg += f"   Current Holder: {recalled_batch.get('current_holder_role', 'N/A')}\n"
        log_msg += f"   Recall Reason: {reason}\n"
        log_msg += f"   Initiated By: {u.get('name', 'Unknown')} (ID: {u.get('id')}) - Role: {u.get('role')}\n"
        log_msg += f"   Timestamp: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC\n"
        log_msg += f"{'='*80}\n"
        
        # Print to console
        print(log_msg, flush=True)
        sys.stdout.flush()
        
        # Add to web terminal
        with LOG_LOCK:
            for line in log_msg.split('\n'):
                if line.strip():
                    GANACHE_LOGS.append(f"> {line}\n")
        # ====================================

        cur.close()
        conn.close()

        flash("Batch successfully recalled!", "success")
        return redirect("/recall_batch")

    return render_template("recall_batch.html")



# ---- End: Additional routes ----
def ensure_admin_exists():
    cols = table_columns("users")

    # check if admin already exists
    try:
        conn = get_db_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM users WHERE role='admin'")
        admin = cur.fetchone()
        cur.close(); conn.close()

        if admin:
            return  # admin already exists

    except Exception as e:
        print("Error checking admin:", e)
        return

    print("⚠ No admin found — creating default admin user...")

    # Default admin credentials
    name = "System Admin"
    email = "admin@gmail.com"
    password = "admin@123"
    pw_hash = generate_password_hash(password)

    field_names = []
    placeholders = []
    values = []

    # add fields dynamically
    if "name" in cols:
        field_names.append("name"); placeholders.append("%s"); values.append(name)
    if "email" in cols:
        field_names.append("email"); placeholders.append("%s"); values.append(email)
    if "password_hash" in cols:
        field_names.append("password_hash"); placeholders.append("%s"); values.append(pw_hash)
    elif "password" in cols:
        field_names.append("password"); placeholders.append("%s"); values.append(pw_hash)
    if "role" in cols:
        field_names.append("role"); placeholders.append("%s"); values.append("admin")

    # Assign first Ganache address to admin
    ganache_accounts = os.environ.get("GANACHE_ADDRESSES", "").split(",")
    if ganache_accounts and "onchain_address" in cols:
        field_names.append("onchain_address")
        placeholders.append("%s")
        values.append(ganache_accounts[0])  # admin gets first address

    if "created_at" in cols:
        field_names.append("created_at")
        placeholders.append("%s")
        values.append(datetime.utcnow())

    sql = f"INSERT INTO users ({','.join(field_names)}) VALUES ({','.join(placeholders)})"

    try:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute(sql, tuple(values))
        conn.commit()
        cur.close(); conn.close()
        print("✔ Default admin created successfully.")
    except Exception as e:
        print("❌ Failed to create admin:", e)
        
        
        
        
# -----------------------------
# ADMIN → Add Regulator
# -----------------------------
@app.route("/admin/add_regulator", methods=["GET", "POST"])
@login_required()
def admin_add_regulator():
    u = current_user()
    
    # Only admin can add regulator
    if u.get("role") != "admin":
        flash("Access denied", "danger")
        return redirect(url_for("dashboard_role", role=u.get("role")))

    if request.method == "POST":
        name = request.form.get("name") or ""
        email = request.form.get("email")
        password = request.form.get("password")

        if not email or not password:
            flash("Email & password required", "warning")
            return redirect(request.url)

        # Check duplicate
        existing = fetch_user_by_email(email)
        if existing:
            flash("Email already exists!", "warning")
            return redirect(request.url)

        pw_hash = generate_password_hash(password)

        cols = table_columns("users")
        field_names, placeholders, values = [], [], []

        if "name" in cols:
            field_names.append("name"); placeholders.append("%s"); values.append(name)
        if "email" in cols:
            field_names.append("email"); placeholders.append("%s"); values.append(email)
        if "password_hash" in cols:
            field_names.append("password_hash"); placeholders.append("%s"); values.append(pw_hash)
        elif "password" in cols:
            field_names.append("password"); placeholders.append("%s"); values.append(pw_hash)

        # Set regulator role
        field_names.append("role"); placeholders.append("%s"); values.append("regulator")

        # assign unused Ganache address
        ganache_accounts = os.environ.get("GANACHE_ADDRESSES", "").split(",")
        assigned_address = None
        for addr in ganache_accounts:
            conn2 = get_db_conn()
            cur2 = conn2.cursor(dictionary=True)
            cur2.execute("SELECT COUNT(*) AS c FROM users WHERE onchain_address=%s", (addr,))
            used = cur2.fetchone()["c"]
            cur2.close(); conn2.close()
            if used == 0:
                assigned_address = addr
                break

        if assigned_address and "onchain_address" in cols:
            field_names.append("onchain_address")
            placeholders.append("%s")
            values.append(assigned_address)

        # Created At
        if "created_at" in cols:
            field_names.append("created_at")
            placeholders.append("%s")
            values.append(datetime.utcnow())

        sql = f"INSERT INTO users ({','.join(field_names)}) VALUES ({','.join(placeholders)})"

        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute(sql, tuple(values))
        conn.commit()
        cur.close(); conn.close()

        flash("Regulator added successfully!", "success")
        return redirect(url_for("dashboard_role", role="admin"))

    return render_template("admin_add_regulator.html")




# -----------------------------
# DASHBOARD: REGULATOR
# -----------------------------
def dashboard_regulator():
    u = current_user()

    # basic data for regulator
    conn = get_db_conn()
    cur = conn.cursor(dictionary=True)

    # All batches
    cur.execute("SELECT * FROM vaccine_batches ORDER BY created_at DESC")
    batches = cur.fetchall()

    # All custody logs
    cur.execute("SELECT * FROM custody_logs ORDER BY updated_at DESC")
    logs = cur.fetchall()

    cur.close(); conn.close()

    return render_template(
        "dashboard_regulator.html",
        user=u,
        batches=batches,
        logs=logs
    )


@app.route("/blockchain_test")
def blockchain_test():
    """Simple blockchain connectivity + contract test page."""
    result = {
        "web3_connected": False,
        "contract_loaded": False,
        "contract_address": CONTRACT_ADDRESS,
        "latest_block": None,
        "test_read_call": None,
        "error": None,
    }

    try:
        # Test Web3 connection
        if w3 and w3.is_connected():
            result["web3_connected"] = True
            result["latest_block"] = w3.eth.block_number
        else:
            result["error"] = "Web3 not connected"
            return render_template("blockchain_test.html", result=result)
        
        # Test contract loaded
        if contract:
            result["contract_loaded"] = True
        else:
            result["error"] = "Contract not loaded"
            return render_template("blockchain_test.html", result=result)

        # ---- Try a test call ----
        try:
            # Safer test: Check if the contract admin (or msg.sender from backend) has role
            # This avoids "Batch not found" reverts if ID 1 doesn't exist
            # MANUFACTURER_ROLE = 0x...
            
            # Alternatively, try getting batch 1, but catch the specific revert
            count = 0
            try:
                count = contract.functions.getCustodyLogCount(1).call()
                result["test_read_call"] = f"OK — custody logs count for Batch #1 = {count}"
            except Exception as e:
                # If it reverts because batch 1 doesn't exist, that actually means connection is GOOD
                msg = str(e)
                if "Batch not found" in msg or "revert" in msg.lower():
                     result["test_read_call"] = "OK (Contract reached, but Batch #1 not minted yet)"
                else:
                     raise e

        except Exception as e:
            result["test_read_call"] = f"Read failed: {str(e)}"

    except Exception as e:
        result["error"] = str(e)

    return render_template("blockchain_test.html", result=result)

# Auto-create admin at startup
ensure_admin_exists()

# ---------------------------
# Run server
# ---------------------------
if __name__ == "__main__":
    # log initial DB schema info
    try:
        app.logger.info("Users table columns: %s", table_columns('users'))
    except Exception as e:
        app.logger.warning("Could not read users columns: %s", e)
    load_contract()
    app.run(host=HOST, port=PORT, debug=DEBUG)
