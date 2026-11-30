import os, json, sqlite3, secrets, hashlib, hmac, time, re, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

ROOT=Path(__file__).resolve().parent
DB=Path(os.environ.get('ANIMETRACK_DB',str(ROOT/'data'/'animetrack.sqlite3')))
INVITE=os.environ.get('ANIMETRACK_INVITE','')
SECURE=os.environ.get('ANIMETRACK_SECURE_COOKIE','0')=='1'
TTL=30*24*3600
LIMIT=2_000_000
lock=threading.Lock(); attempts={}

def connect():
    c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c

def init():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with connect() as c:
        c.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, password TEXT NOT NULL, collection TEXT NOT NULL DEFAULT '[]', revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires INTEGER NOT NULL);
        ''')

def password_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),600_000).hex()

def token_hash(token): return hashlib.sha256(token.encode()).hexdigest()

def limited(ip):
    now=time.time()
    with lock:
        for k,v in list(attempts.items()):
            if now-v[0]>300: attempts.pop(k,None)
        t,n=attempts.get(ip,(now,0)); attempts[ip]=(t,n+1); return n>=12

def validate_entries(a):
    if not isinstance(a,list) or len(a)>5000: raise ValueError('Некорректная коллекция')
    result=[]; ids=set()
    def string(x,k,n):
        v=x.get(k,'');
        if not isinstance(v,str) or len(v)>n: raise ValueError('Некорректное поле: '+k)
        return v
    def num(x,k,lo,hi):
        v=x.get(k); 
        if v is not None and (type(v) is not int or not lo<=v<=hi): raise ValueError('Некорректное число: '+k)
        return v
    for x in a:
        if not isinstance(x,dict): raise ValueError('Некорректная запись')
        i=string(x,'id',100); title=string(x,'title',160).strip(); status=string(x,'status',20)
        if not i or i in ids or not title or status not in ('done','watching','paused','planned','dropped'): raise ValueError('Некорректная запись')
        ids.add(i); ep=num(x,'episode',0,99999); total=num(x,'total',1,99999)
        if ep is not None and total is not None and ep>total: raise ValueError('Серия превышает общее число')
        image=string(x,'image',2000)
        if image and not image.startswith('https://'): raise ValueError('Некорректный адрес постера')
        favorite=x.get('favorite',False)
        if type(favorite) is not bool: raise ValueError('Некорректное избранное')
        result.append(dict(id=i,title=title,status=status,progress=string(x,'progress',180),season=num(x,'season',1,999),episode=ep,total=total,minutes=num(x,'minutes',1,600),score=num(x,'score',1,10),notes=string(x,'notes',3000),image=image,malId=num(x,'malId',1,99999999),genres=string(x,'genres',250),favorite=favorite))
    return result

class Handler(BaseHTTPRequestHandler):
    server_version='AnimeTrack/0.3'
    def end_headers(self):
        self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('X-Frame-Options','DENY'); super().end_headers()
    def reply(self,status,data,cookie=None):
        b=json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b)))
        if cookie: self.send_header('Set-Cookie',cookie)
        self.end_headers(); self.wfile.write(b)
    def cookie(self,t,maxage): return f'animetrack_session={t}; Path=/; HttpOnly; SameSite=Strict; Max-Age={maxage}'+('; Secure' if SECURE else '')
    def session(self,c):
        try: t=SimpleCookie(self.headers.get('Cookie','')).get('animetrack_session'); t=t.value if t else ''
        except Exception: t=''
        if not t or len(t)>100: return None,None
        k=token_hash(t); u=c.execute('SELECT users.* FROM users JOIN sessions ON users.id=sessions.user_id WHERE sessions.token=? AND sessions.expires>?',(k,int(time.time()))).fetchone(); return u,k
    def payload(self,u): return {'username':u['username'],'entries':json.loads(u['collection']),'revision':u['revision']}
    def read_json(self):
        if self.headers.get('X-AnimeTrack')!='1' or self.headers.get_content_type()!='application/json': raise ValueError('Недопустимый запрос')
        n=int(self.headers.get('Content-Length','0'))
        if not 0<n<=LIMIT: raise ValueError('Недопустимый размер запроса')
        d=json.loads(self.rfile.read(n));
        if not isinstance(d,dict): raise ValueError('Некорректный запрос')
        return d
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/api/me':
            with connect() as c:
                u,_=self.session(c); self.reply(200,self.payload(u)) if u else self.reply(401,{'error':'Войди в аккаунт'})
            return
        names={'/':'index.html','/index.html':'index.html','/manifest.json':'manifest.json','/icon.png':'icon.png','/icon-512.png':'icon-512.png','/sw.js':'sw.js'}
        if path not in names: self.reply(404,{'error':'Не найдено'}); return
        f=ROOT/'docs'/names[path]; b=f.read_bytes(); ext=f.suffix;
        if ext=='.html': b=b.replace(b'const LOCAL=true;',b'const LOCAL=false;',1)
        mime={'.html':'text/html; charset=utf-8','.json':'application/manifest+json','.png':'image/png','.js':'text/javascript; charset=utf-8'}[ext]
        self.send_response(200); self.send_header('Content-Type',mime); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        path=urlsplit(self.path).path
        try: d=self.read_json()
        except (ValueError,TypeError,UnicodeError): self.reply(400,{'error':'Некорректный запрос'}); return
        try:
            with connect() as c:
                if path in ('/api/register','/api/login'):
                    if limited(self.client_address[0]): self.reply(429,{'error':'Слишком много попыток. Попробуй через 5 минут.'}); return
                    name=d.get('username',''); pw=d.get('password','')
                    if not isinstance(name,str) or not isinstance(pw,str) or not re.fullmatch(r'[A-Za-z0-9_]{3,24}',name) or not 8<=len(pw)<=128: self.reply(400,{'error':'Логин: 3–24 латинских символа, цифры или _. Пароль: 8–128 символов.'}); return
                    name=name.lower()
                    if path=='/api/register':
                        invite=d.get('invite','')
                        if not INVITE or not isinstance(invite,str) or not hmac.compare_digest(invite.encode(),INVITE.encode()): self.reply(403,{'error':'Неверный код приглашения или регистрация закрыта'}); return
                        salt=secrets.token_hex(16)
                        try: c.execute('INSERT INTO users(username,salt,password) VALUES(?,?,?)',(name,salt,password_hash(pw,salt)))
                        except sqlite3.IntegrityError: self.reply(409,{'error':'Логин уже занят'}); return
                    u=c.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
                    if path=='/api/login':
                        calc=password_hash(pw,u['salt'] if u else '0'*32)
                        if not u or not hmac.compare_digest(calc,u['password']): self.reply(401,{'error':'Неверный логин или пароль'}); return
                    _,old=self.session(c)
                    if old: c.execute('DELETE FROM sessions WHERE token=?',(old,))
                    t=secrets.token_urlsafe(32); c.execute('DELETE FROM sessions WHERE expires<=?',(int(time.time()),)); c.execute('INSERT INTO sessions VALUES(?,?,?)',(token_hash(t),u['id'],int(time.time())+TTL)); c.commit(); self.reply(200,self.payload(u),self.cookie(t,TTL)); return
                u,k=self.session(c)
                if not u: self.reply(401,{'error':'Сессия истекла. Войди снова.'}); return
                if path=='/api/logout': c.execute('DELETE FROM sessions WHERE token=?',(k,)); c.commit(); self.reply(200,{'ok':True},self.cookie('',0)); return
                if path=='/api/collection':
                    revision=d.get('revision'); entries=validate_entries(d.get('entries'))
                    if type(revision) is not int or revision<0: raise ValueError('Некорректная версия коллекции')
                    r=c.execute('UPDATE users SET collection=?,revision=revision+1 WHERE id=? AND revision=?',(json.dumps(entries,ensure_ascii=False),u['id'],revision))
                    if r.rowcount!=1: self.reply(409,{'error':'Коллекция была изменена на другом устройстве'}); return
                    c.commit(); self.reply(200,{'revision':revision+1}); return
                self.reply(404,{'error':'Не найдено'})
        except ValueError as e: self.reply(400,{'error':str(e)})
        except sqlite3.Error: self.reply(503,{'error':'База временно недоступна'})

if __name__=='__main__':
    init(); port=int(os.environ.get('PORT','8765')); host=os.environ.get('HOST','127.0.0.1')
    print(f'AnimeTrack: http://{host}:{port}',flush=True)
    if not INVITE: print('Регистрация закрыта: задай ANIMETRACK_INVITE.',flush=True)
    ThreadingHTTPServer((host,port),Handler).serve_forever()
