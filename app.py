import os, sqlite3, secrets, re, socket, ipaddress
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urljoin
from functools import wraps
from flask import Flask, request, redirect, session, flash, render_template_string, Response, abort
from werkzeug.security import generate_password_hash, check_password_hash
from bs4 import BeautifulSoup
import requests

try:
    import psycopg2
    from psycopg2.extras import RealDictCursor
except ImportError:
    psycopg2 = None
    RealDictCursor = None

DB=os.environ.get("GIVADU_DB","givadu.db")
DATABASE_URL=os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
SECRET=os.environ.get("GIVADU_SECRET_KEY")
if not SECRET: raise RuntimeError("Configura GIVADU_SECRET_KEY.")
app=Flask(__name__); app.secret_key=SECRET
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax",SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE","0")=="1")
STYLE='''<style>
body{margin:0;background:#081321;color:#edf5ff;font:15px system-ui}.wrap{max-width:1050px;margin:auto;padding:16px}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}.logo{font-size:27px;font-weight:900}.logo span{color:#55aaff}.muted{color:#9eb2cc}.panel{background:#122239;border:1px solid #29415f;border-radius:15px;padding:16px;margin:14px 0}h1{font-size:23px}label{display:block;margin:10px 0 5px;color:#c7d8eb}input,select{width:100%;padding:12px;border-radius:9px;border:1px solid #3b5575;background:#09182a;color:white;box-sizing:border-box}button,.btn{display:inline-block;padding:11px 15px;background:#2589ef;color:white;border:0;border-radius:9px;font-weight:bold;text-decoration:none;cursor:pointer}.nav{display:flex;gap:7px;flex-wrap:wrap}.nav a{background:#203a59;color:white;padding:9px 11px;border-radius:8px;text-decoration:none}.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:9px}.stat{background:#0b192b;border:1px solid #29415f;padding:14px;border-radius:10px}.stat b{display:block;font-size:24px}.stat small{color:#9eb2cc}.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:9px;border-bottom:1px solid #2b405c;vertical-align:top}.scroll{overflow:auto}.flash{background:#244565;padding:10px;border-radius:8px;margin:8px 0}.ok{color:#60d6a2}.bad{color:#ff8e98}.small{font-size:12px}
@media(max-width:650px){.grid{grid-template-columns:1fr 1fr}.row{grid-template-columns:1fr}.wrap{padding:11px}table{min-width:650px}}
</style>'''
LAYOUT='''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{title}} · GIVADU TV</title>'''+STYLE+'''</head><body><div class="wrap"><header class="top"><div><div class="logo">GIVADU<span> TV</span></div><div class="muted small">PANEL IPTV · ADMINISTRACIÓN MÓVIL</div></div>{% if session.get('admin') %}<nav class="nav"><a href="/">Inicio</a><a href="/users">Usuarios</a><a href="/catalog">Catálogo</a><a href="/scanner">Scanner</a><a href="/logout">Salir</a></nav>{% endif %}</header>{% for m in get_flashed_messages() %}<div class="flash">{{m}}</div>{% endfor %}{{body|safe}}<p class="muted small">Usa únicamente contenido propio o autorizado para distribución.</p></div></body></html>'''
class PostgresCursor:
 def __init__(self, cursor): self.cursor=cursor
 def fetchone(self): return self.cursor.fetchone()
 def fetchall(self): return self.cursor.fetchall()
 @property
 def rowcount(self): return self.cursor.rowcount

class PostgresDB:
 def __init__(self):
  self.conn=psycopg2.connect(DATABASE_URL, sslmode="require", connect_timeout=10)
 def __enter__(self): return self
 def __exit__(self, typ, value, tb):
  try:
   if typ is None: self.conn.commit()
   else: self.conn.rollback()
  finally: self.conn.close()
 def execute(self, sql, params=()):
  cur=self.conn.cursor(cursor_factory=RealDictCursor)
  cur.execute(sql.replace("?", "%s"), params)
  return PostgresCursor(cur)
 def executescript(self, script):
  cur=self.conn.cursor()
  for statement in script.split(";"):
   if statement.strip(): cur.execute(statement)

def db():
 if DATABASE_URL:
  if psycopg2 is None: raise RuntimeError("Falta psycopg2. Revisa requirements.txt.")
  return PostgresDB()
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c

def init():
 with db() as c:
  if DATABASE_URL:
   c.executescript('''CREATE TABLE IF NOT EXISTS admins(id BIGSERIAL PRIMARY KEY,username TEXT UNIQUE NOT NULL,password TEXT NOT NULL);
   CREATE TABLE IF NOT EXISTS users(id BIGSERIAL PRIMARY KEY,username TEXT UNIQUE NOT NULL,password TEXT NOT NULL,token TEXT UNIQUE NOT NULL,expires TEXT NOT NULL,max_connections INTEGER NOT NULL,active BOOLEAN DEFAULT TRUE);
   CREATE TABLE IF NOT EXISTS streams(id BIGSERIAL PRIMARY KEY,title TEXT NOT NULL,category TEXT NOT NULL,url TEXT NOT NULL,enabled BOOLEAN DEFAULT TRUE);''')
  else:
   c.executescript('''CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT);
   CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,token TEXT UNIQUE,expires TEXT,max_connections INTEGER,active INTEGER DEFAULT 1);
   CREATE TABLE IF NOT EXISTS streams(id INTEGER PRIMARY KEY,title TEXT,category TEXT,url TEXT,enabled INTEGER DEFAULT 1);''')
  if not c.execute("SELECT 1 FROM admins LIMIT 1").fetchone():
   pw=os.getenv("GIVADU_ADMIN_PASSWORD")
   if not pw: raise RuntimeError("Define GIVADU_ADMIN_PASSWORD antes de iniciar.")
   c.execute("INSERT INTO admins(username,password) VALUES(?,?)",(os.getenv("GIVADU_ADMIN_USER","admin"),generate_password_hash(pw)))
init()
def page(title,body,**kw): return render_template_string(LAYOUT,title=title,body=render_template_string(body,**kw))
def protected(f):
 @wraps(f)
 def w(*a,**k):
  if not session.get("admin"): return redirect("/login")
  return f(*a,**k)
 return w
def alive(u):
 try:return datetime.fromisoformat(u["expires"])>=datetime.now(timezone.utc)
 except:return False
def good_url(u):
 p=urlparse(u); return p.scheme in ("http","https") and bool(p.hostname) and not p.username and not p.password
@app.route("/login",methods=["GET","POST"])
def login():
 if request.method=="POST":
  with db() as c:a=c.execute("SELECT * FROM admins WHERE username=?",(request.form.get("username",""),)).fetchone()
  if a and check_password_hash(a["password"],request.form.get("password","")):
   session.clear();session["admin"]=a["username"];return redirect("/")
  flash("Usuario o contraseña incorrectos.")
 return page("Acceso",'''<div class="panel" style="max-width:430px;margin:8vh auto"><h1>Iniciar sesión</h1><form method="post"><label>Administrador</label><input name="username" required><label>Contraseña</label><input name="password" type="password" required><p><button>ENTRAR</button></p></form></div>''')
@app.get("/logout")
def logout():session.clear();return redirect("/login")
@app.get("/")
@protected
def home():
 with db() as c:
  us=c.execute("SELECT * FROM users").fetchall(); st=c.execute("SELECT COUNT(*) n FROM streams WHERE enabled=1").fetchone()["n"]
 active=sum(1 for u in us if u["active"] and alive(u))
 return page("Inicio", '''<h1>Panel principal</h1><div class="grid"><div class="stat"><b>{{n}}</b><small>Usuarios</small></div><div class="stat"><b>{{a}}</b><small>Usuarios activos</small></div><div class="stat"><b>{{s}}</b><small>Streams habilitados</small></div><div class="stat"><b>Web</b><small>Scanner móvil</small></div></div><div class="panel"><h2>GIVADU TV</h2><p class="muted">Administra cuentas, vencimientos, catálogo y listas M3U desde Chrome en Android.</p><div class="nav"><a href="/users">Crear usuarios</a><a href="/catalog">Agregar contenido</a><a href="/scanner">Analizar página</a></div></div>''',n=len(us),a=active,s=st)
@app.route("/users",methods=["GET","POST"])
@protected
def users():
 if request.method=="POST":
  name=request.form.get("username","").strip();pw=request.form.get("password","")
  try:days=max(1,min(3650,int(request.form.get("days","30"))));mc=max(1,min(10,int(request.form.get("mc","1"))))
  except:days,mc=30,1
  if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}",name) or len(pw)<10:flash("Usuario inválido o contraseña menor de 10 caracteres.")
  else:
   try:
    exp=(datetime.now(timezone.utc)+timedelta(days=days)).isoformat();token=secrets.token_urlsafe(32)
    with db() as c:c.execute("INSERT INTO users(username,password,token,expires,max_connections) VALUES(?,?,?,?,?)",(name,generate_password_hash(pw),token,exp,mc))
    flash("Usuario creado. Su lista está disponible en la tabla.")
   except Exception as e:
    if "unique" in str(e).lower() or "duplicate" in str(e).lower(): flash("El usuario ya existe.")
    else: raise
  return redirect("/users")
 with db() as c:rows=c.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
 return page("Usuarios", '''<div class="panel"><h1>Crear usuario</h1><form method="post"><div class="row"><div><label>Usuario</label><input name="username" required minlength="3" maxlength="32"></div><div><label>Contraseña (10+ caracteres)</label><input name="password" type="password" required minlength="10"></div><div><label>Vigencia en días</label><input name="days" type="number" value="30" min="1" max="3650"></div><div><label>Conexiones permitidas (configuración)</label><input name="mc" type="number" value="1" min="1" max="10"></div></div><p><button>CREAR USUARIO</button></p></form></div><div class="panel"><h2>Usuarios</h2><div class="scroll"><table><tr><th>Usuario</th><th>Vencimiento</th><th>Estado</th><th>Lista M3U</th><th>Acciones</th></tr>{% for u in rows %}<tr><td>{{u.username}}</td><td>{{u.expires[:10]}}</td><td>{% if u.active and alive(u) %}<span class="ok">Activo</span>{% else %}<span class="bad">Suspendido/vencido</span>{% endif %}</td><td><a href="/m3u/{{u.token}}">Abrir lista</a></td><td><form method="post" action="/users/{{u.id}}/toggle"><button>Activar / suspender</button></form><form method="post" action="/users/{{u.id}}/renew"><button>Renovar 30 días</button></form></td></tr>{% endfor %}</table></div></div>''',rows=rows,alive=alive)
@app.post("/users/<int:i>/toggle")
@protected
def toggle(i):
 with db() as c:
  u=c.execute("SELECT active FROM users WHERE id=?",(i,)).fetchone()
  if u:c.execute("UPDATE users SET active=? WHERE id=?",(not u["active"],i))
 return redirect("/users")
@app.post("/users/<int:i>/renew")
@protected
def renew(i):
 with db() as c:
  u=c.execute("SELECT expires FROM users WHERE id=?",(i,)).fetchone()
  if u:
   try:old=datetime.fromisoformat(u["expires"])
   except:old=datetime.now(timezone.utc)
   c.execute("UPDATE users SET expires=?,active=1 WHERE id=?",( (max(old,datetime.now(timezone.utc))+timedelta(days=30)).isoformat(),i))
 return redirect("/users")
@app.route("/catalog",methods=["GET","POST"])
@protected
def catalog():
 if request.method=="POST":
  title=request.form.get("title","").strip();cat=request.form.get("category","Películas");url=request.form.get("url","").strip()
  if not title or not good_url(url):flash("Agrega título y URL HTTP/HTTPS válida.")
  else:
   with db() as c:c.execute("INSERT INTO streams(title,category,url) VALUES(?,?,?)",(title,cat,url))
   flash("Contenido agregado.")
  return redirect("/catalog")
 with db() as c:rows=c.execute("SELECT * FROM streams ORDER BY category,title").fetchall()
 return page("Catálogo", '''<div class="panel"><h1>Agregar contenido autorizado</h1><form method="post"><label>Título</label><input name="title" required><label>Categoría</label><select name="category"><option>TV / Canales</option><option>Películas</option><option>Series</option><option>Audio</option><option>Otros</option></select><label>URL del stream</label><input name="url" type="url" required><p><button>AGREGAR</button></p></form></div><div class="panel"><h2>Catálogo</h2><div class="scroll"><table><tr><th>Título</th><th>Categoría</th><th>URL</th><th>Estado</th><th></th></tr>{% for x in rows %}<tr><td>{{x.title}}</td><td>{{x.category}}</td><td><a href="{{x.url}}" target="_blank" rel="noopener">Abrir</a></td><td>{{"Activo" if x.enabled else "Oculto"}}</td><td><form method="post" action="/catalog/{{x.id}}/toggle"><button>Cambiar</button></form></td></tr>{% endfor %}</table></div></div>''',rows=rows)
@app.post("/catalog/<int:i>/toggle")
@protected
def stream_toggle(i):
 with db() as c:
  x=c.execute("SELECT enabled FROM streams WHERE id=?",(i,)).fetchone()
  if x:c.execute("UPDATE streams SET enabled=? WHERE id=?",(not x["enabled"],i))
 return redirect("/catalog")
@app.get("/m3u/<token>")
def m3u(token):
 with db() as c:
  u=c.execute("SELECT * FROM users WHERE token=?",(token,)).fetchone()
  if not u or not u["active"] or not alive(u):abort(403)
  streams=c.execute("SELECT * FROM streams WHERE enabled=1 ORDER BY category,title").fetchall()
 lines=["#EXTM3U"]
 for s in streams:lines += [f'#EXTINF:-1 group-title="{s["category"]}",{s["title"]}',s["url"]]
 return Response("\n".join(lines)+"\n",mimetype="audio/x-mpegurl")
def public_url(u):
 if not good_url(u):return False
 try:
  for info in socket.getaddrinfo(urlparse(u).hostname,urlparse(u).port or (443 if urlparse(u).scheme=="https" else 80),type=socket.SOCK_STREAM):
   if not ipaddress.ip_address(info[4][0]).is_global:return False
  return True
 except:return False
@app.route("/scanner",methods=["GET","POST"])
@protected
def scanner():
 results=[]
 if request.method=="POST":
  start=request.form.get("url","").strip()
  if not public_url(start):flash("URL inválida o dominio no público.")
  else:
   try:
    r=requests.get(start,timeout=8,headers={"User-Agent":"GIVADU-TV-Scanner/1.0"},allow_redirects=False)
    if r.is_redirect:raise ValueError("Redirección no seguida por seguridad.")
    soup=BeautifulSoup(r.text[:1000000],"html.parser")
    for tag,attr in (("a","href"),("video","src"),("audio","src"),("source","src"),("iframe","src")):
     for el in soup.find_all(tag):
      raw=el.get(attr)
      if not raw:continue
      link=urljoin(start,raw);path=urlparse(link).path.lower()
      if path.endswith((".m3u8",".m3u",".mp4",".mkv",".webm",".ts",".mp3",".aac")):
       label=raw.split("/")[-1] or "Stream detectado"
       kind="Serie" if re.search(r"s\\d+e\\d+|temporada",raw,re.I) else ("Playlist" if path.endswith((".m3u8",".m3u")) else ("Audio" if path.endswith((".mp3",".aac")) else "Video / posible película"))
       results.append((kind,label,link))
    flash(f"Análisis terminado: {len(results)} enlaces visibles. Revisa los derechos antes de agregarlos.")
   except Exception as e:flash("No se pudo analizar: "+str(e))
 return page("Scanner", '''<div class="panel"><h1>Scanner web para Android</h1><p class="muted">Detecta enlaces multimedia publicados en el HTML accesible. No ejecuta reproductores JS ni evade DRM, cuentas o tokens privados.</p><form method="post"><label>URL pública</label><input name="url" type="url" placeholder="https://sitio-autorizado.example" required><p><button>ESCANEAR</button></p></form></div><div class="panel"><h2>Resultados ({{results|length}})</h2><div class="scroll"><table><tr><th>Tipo</th><th>Nombre</th><th>URL</th></tr>{% for r in results %}<tr><td>{{r[0]}}</td><td>{{r[1]}}</td><td><a href="{{r[2]}}" target="_blank" rel="noopener">Abrir</a></td></tr>{% endfor %}</table></div></div>''',results=results)
@app.get("/health")
def health():return {"status":"ok","service":"GIVADU TV"}
if __name__=="__main__":app.run(host="0.0.0.0",port=int(os.getenv("PORT","8000")))
