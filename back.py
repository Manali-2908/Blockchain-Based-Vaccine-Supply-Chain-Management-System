# app.py
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from passlib.hash import bcrypt
import os
from datetime import datetime

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "devsecret")

# MySQL / XAMPP settings
DB_USER = os.environ.get("MYSQL_USER", "root")
DB_PASS = os.environ.get("MYSQL_PASS", "")
DB_HOST = os.environ.get("MYSQL_HOST", "127.0.0.1")
DB_NAME = os.environ.get("MYSQL_DB", "vaccine_chain")

app.config['SQLALCHEMY_DATABASE_URI'] = f"mysql+pymysql://{DB_USER}:{DB_PASS}@{DB_HOST}/{DB_NAME}"
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)

# Models
class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.Enum('manufacturer','distributor','healthcare','regulator','admin', name='role_types'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def verify_password(self, pwd):
        return bcrypt.verify(pwd, self.password_hash)

# Initialize DB (first-run)
@app.before_first_request
def create_tables():
    db.create_all()

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/role')
def role_select():
    r = request.args.get('type')
    if r:
        return render_template('role_select.html', role=r)
    return redirect(url_for('home'))

@app.route('/register/<role>', methods=['GET','POST'])
def register_role(role):
    if role not in ['manufacturer','distributor','healthcare','regulator','admin']:
        return "Invalid role", 400
    if request.method == 'POST':
        name = request.form.get('name')
        email = request.form.get('email')
        password = request.form.get('password')
        if not all([name,email,password]):
            flash("All fields required", "error")
            return redirect(request.url)
        if User.query.filter_by(email=email).first():
            flash("Email already registered", "error")
            return redirect(request.url)
        pwd_hash = bcrypt.hash(password)
        u = User(name=name,email=email,password_hash=pwd_hash,role=role)
        db.session.add(u)
        db.session.commit()
        flash("Registered. You can login now.", "success")
        return redirect(url_for('login_role', role=role))
    return render_template('register_role.html', role=role)

@app.route('/login/<role>', methods=['GET','POST'])
def login_role(role):
    if role not in ['manufacturer','distributor','healthcare','regulator','admin']:
        return "Invalid role", 400
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        u = User.query.filter_by(email=email, role=role).first()
        if not u or not u.verify_password(password):
            flash("Invalid credentials", "error")
            return redirect(request.url)
        session['user'] = {'id': u.id, 'name': u.name, 'role': u.role, 'email': u.email}
        flash("Logged in", "success")
        return redirect(url_for('dashboard_role', role=role))
    return render_template('login_role.html', role=role)

@app.route('/logout')
def logout():
    session.pop('user', None)
    flash("Logged out", "info")
    return redirect(url_for('home'))

@app.route('/dashboard/<role>')
def dashboard_role(role):
    if 'user' not in session:
        return redirect(url_for('login_role', role=role))
    if session['user']['role'] != role:
        flash("Role mismatch", "error")
        return redirect(url_for('home'))
    # Render role-specific dashboard
    if role == 'manufacturer':
        return render_template('dashboard_manufacturer.html', user=session['user'])
    if role == 'distributor':
        return render_template('dashboard_distributor.html', user=session['user'])
    if role == 'healthcare':
        return render_template('dashboard_healthcare.html', user=session['user'])
    if role == 'regulator':
        return render_template('dashboard_regulator.html', user=session['user'])
    if role == 'admin':
        return render_template('dashboard_admin.html', user=session['user'])
    return "Invalid role", 400

# Small API to check session
@app.route('/api/session')
def api_session():
    return jsonify(session.get('user', None))


@app.route('/api/users')
def api_users():
    if 'user' not in session or session['user']['role'] != 'admin':
        return jsonify({"error":"unauthorized"}), 403
    users = User.query.order_by(User.created_at.desc()).all()
    arr = [{"id":u.id,"name":u.name,"email":u.email,"role":u.role,"created_at":str(u.created_at)} for u in users]
    return jsonify(arr)


if __name__ == '__main__':
    app.run(debug=True)
