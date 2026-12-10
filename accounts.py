import sqlite3, secrets, hashlib, hmac, json, re, time
from pathlib import Path
from http.cookies import SimpleCookie
DB=Path(__file__).with_name('lookmate_accounts.sqlite3')
ORIGIN={'http://127.0.0.1:8000','http://localhost:8000'}
def connect():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT UNIQUE, salt TEXT, pw TEXT, state TEXT); CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, uid TEXT, expiry INTEGER); CREATE TABLE IF NOT EXISTS posts(id TEXT PRIMARY KEY, uid TEXT, title TEXT, body TEXT, image TEXT, ts INTEGER); CREATE TABLE IF NOT EXISTS likes(uid TEXT,pid TEXT,PRIMARY KEY(uid,pid)); CREATE TABLE IF NOT EXISTS comments(id TEXT PRIMARY KEY,uid TEXT,pid TEXT,body TEXT,ts INTEGER); CREATE TABLE IF NOT EXISTS follows(uid TEXT,target TEXT,PRIMARY KEY(uid,target));'''); c.execute("CREATE TABLE IF NOT EXISTS plans(uid TEXT PRIMARY KEY, plus INTEGER NOT NULL DEFAULT 0)"); c.execute("CREATE TABLE IF NOT EXISTS usage(uid TEXT, month TEXT, feature TEXT, count INTEGER NOT NULL, PRIMARY KEY(uid,month,feature))"); return c
def digest(p,s): return hashlib.pbkdf2_hmac('sha256',p.encode(),bytes.fromhex(s),600000).hex()
def tokenhash(t): return hashlib.sha256(t.encode()).hexdigest()
from datetime import datetime, timezone, timedelta
LIMITS={'chat':5,'analysis':10,'background':20}
PLUS_LIMITS={'chat':100,'analysis':100,'background':200}
def month(): return datetime.now(timezone(timedelta(hours=9))).strftime('%Y-%m')
def plan(c,u):
    uid=u['id']; old=json.loads(u['state']) if u['state'] else {}
    if not c.execute('SELECT 1 FROM plans WHERE uid=?',(uid,)).fetchone():
        c.execute('INSERT INTO plans VALUES(?,?)',(uid,int(old.get('plus') is True)))
        for k in LIMITS:
            n=old.get('usage',{}).get(month()+'-'+k,0)
            if type(n) is int and n>0: c.execute('INSERT OR IGNORE INTO usage VALUES(?,?,?,?)',(uid,month(),k,n))
        c.commit()
    plus=bool(c.execute('SELECT plus FROM plans WHERE uid=?',(uid,)).fetchone()[0])
    usage={m+'-'+k:n for m,k,n in c.execute('SELECT month,feature,count FROM usage WHERE uid=?',(uid,))}
    return {'plus':plus,'usage':usage,'month':month()}
def session_user(c,h):
    cookie=SimpleCookie(h.headers.get('Cookie','')); tok=cookie.get('lm_session')
    return c.execute('SELECT users.* FROM users JOIN sessions ON users.id=sessions.uid WHERE token=? AND expiry>?',(tokenhash(tok.value) if tok else '',int(time.time()))).fetchone()
def check_usage(h,feature):
    with connect() as c:
        u=session_user(c,h)
        if not u: return None,True
        p=plan(c,u); return u['id'],p['usage'].get(p['month']+'-'+feature,0)<(PLUS_LIMITS if p['plus'] else LIMITS)[feature]
def record_usage(uid,feature):
    with connect() as c:
        c.execute('INSERT INTO usage VALUES(?,?,?,1) ON CONFLICT(uid,month,feature) DO UPDATE SET count=count+1',(uid,month(),feature)); c.commit()
def handle(h):
    if not h.path.startswith('/account/'): return False
    def reply(code,data,cookie=None):
        b=json.dumps(data,ensure_ascii=False).encode(); h.send_response(code); h.send_header('Content-Type','application/json; charset=utf-8'); h.send_header('Cache-Control','no-store'); h.send_header('Content-Length',str(len(b)))
        if cookie: h.send_header('Set-Cookie',cookie)
        h.end_headers(); h.wfile.write(b); return True
    try:
        if h.headers.get('Origin') not in ORIGIN: return reply(403,{'error':'허용되지 않은 요청'})
        n=int(h.headers.get('Content-Length','0'))
        if not 0<n<=80*1024*1024: return reply(400,{'error':'요청 크기 초과'})
        d=json.loads(h.rfile.read(n)); action=h.path.split('/')[-1]
        if not isinstance(d,dict): raise ValueError('잘못된 요청')
        with connect() as c:
            cookie=SimpleCookie(h.headers.get('Cookie','')); tok=cookie.get('lm_session'); th=tokenhash(tok.value) if tok else ''
            u=c.execute('SELECT users.* FROM users JOIN sessions ON users.id=sessions.uid WHERE token=? AND expiry>?',(th,int(time.time()))).fetchone()
            if action in ('register','login'):
                name=d.get('name','').strip().lower(); pw=d.get('password','')
                if not re.fullmatch(r'[a-z0-9_]{3,24}',name) or not isinstance(pw,str) or not 8<=len(pw)<=128: return reply(400,{'error':'아이디 영문 소문자·숫자·밑줄 3~24자, 비밀번호 8~128자'})
                if action=='register':
                    salt=secrets.token_hex(16)
                    try: c.execute('INSERT INTO users VALUES(?,?,?,?,NULL)',(secrets.token_hex(16),name,salt,digest(pw,salt)))
                    except sqlite3.IntegrityError: return reply(409,{'error':'이미 사용 중인 아이디'})
                u=c.execute('SELECT * FROM users WHERE name=?',(name,)).fetchone()
                if not u or not hmac.compare_digest(u['pw'],digest(pw,u['salt'])): return reply(401,{'error':'아이디 또는 비밀번호 확인'})
                t=secrets.token_urlsafe(32); c.execute('DELETE FROM sessions WHERE token=? OR expiry<=?',(th,int(time.time()))); c.execute('INSERT INTO sessions VALUES(?,?,?)',(tokenhash(t),u['id'],int(time.time())+86400*7)); c.commit()
                return reply(200,{'name':name},'lm_session='+t+'; Path=/; HttpOnly; SameSite=Strict; Max-Age=604800')
            if action=='me': return reply(200,{'name':u['name'] if u else None,'state':json.loads(u['state']) if u and u['state'] else None,'plan':plan(c,u) if u else None})
            if action=='logout':
                c.execute('DELETE FROM sessions WHERE token=?',(th,)); c.commit(); return reply(200,{},'lm_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0')
            if not u: return reply(401,{'error':'로그인이 필요합니다'})
            uid=u['id']
            if d.get('expected')!=u['name']: return reply(409,{'error':'다른 탭에서 계정이 변경되었습니다. 새로고침하세요.'})
            if action=='plan': return reply(200,plan(c,u))
            if action=='set_plan':
                plan(c,u)
                if type(d.get('plus')) is not bool: raise ValueError('등급 오류')
                c.execute('UPDATE plans SET plus=? WHERE uid=?',(int(d['plus']),uid)); c.commit(); return reply(200,plan(c,u))
            if action=='save':
                s=d.get('state');
                if not isinstance(s,dict) or not all(isinstance(s.get(k),list) for k in ('clothes','closets','calendar','favorites','products')) or not isinstance(s.get('profile'),dict): raise ValueError('저장 형식 오류')
                p=plan(c,u); old=json.loads(u['state']) if u['state'] else {}
                if not p['plus'] and (len(s['clothes'])>max(100,len(old.get('clothes',[]))) or len(s['closets'])>max(3,len(old.get('closets',[])))): return reply(403,{'error':'Free 등록 한도 초과. 기존 의류는 유지됩니다.'})
                s['plus']=p['plus']; s['usage']=p['usage']
                c.execute('UPDATE users SET state=? WHERE id=?',(json.dumps(s,ensure_ascii=False),uid)); c.commit(); return reply(200,p)
            if action in ('poll_create','poll_list','poll_vote'):
                c.execute('CREATE TABLE IF NOT EXISTS lm_polls(id TEXT PRIMARY KEY, uid TEXT, looks TEXT, ts INTEGER)')
                c.execute('CREATE TABLE IF NOT EXISTS lm_votes(pid TEXT, uid TEXT, choice INTEGER, PRIMARY KEY(pid,uid))')
                if action=='poll_create':
                    looks=d.get('looks')
                    if not isinstance(looks,list) or len(looks)!=2 or not all(isinstance(x,str) and 0<len(x)<=1000 for x in looks): raise ValueError('코디 형식 오류')
                    c.execute('INSERT INTO lm_polls VALUES(?,?,?,?)',(secrets.token_hex(16),uid,json.dumps(looks,ensure_ascii=False),time.time_ns()))
                elif action=='poll_vote':
                    pid=d.get('id'); choice=d.get('choice')
                    if type(choice) is not int or choice not in (0,1) or not c.execute('SELECT 1 FROM lm_polls WHERE id=?',(pid,)).fetchone(): raise ValueError('투표 오류')
                    c.execute('INSERT INTO lm_votes VALUES(?,?,?) ON CONFLICT(pid,uid) DO UPDATE SET choice=excluded.choice',(pid,uid,choice))
                else:
                    rows=[]
                    for p in c.execute('SELECT lm_polls.*,users.name FROM lm_polls JOIN users ON users.id=lm_polls.uid ORDER BY ts DESC LIMIT 100').fetchall():
                        mine=c.execute('SELECT choice FROM lm_votes WHERE pid=? AND uid=?',(p['id'],uid)).fetchone()
                        rows.append(dict(id=p['id'],author=p['name'],looks=json.loads(p['looks']),counts=[c.execute('SELECT count(*) FROM lm_votes WHERE pid=? AND choice=?',(p['id'],i)).fetchone()[0] for i in (0,1)],mine=mine[0] if mine else None))
                    return reply(200,{'polls':rows})
                c.commit(); return reply(200,{})
            if action=='feed':
                rows=[]
                for p in c.execute('SELECT posts.*,users.name FROM posts JOIN users ON posts.uid=users.id ORDER BY ts DESC LIMIT 100').fetchall():
                    pid=p['id']; rows.append(dict(id=pid,author=p['name'],title=p['title'],body=p['body'],image=p['image'],mine=p['uid']==uid,liked=bool(c.execute('SELECT 1 FROM likes WHERE uid=? AND pid=?',(uid,pid)).fetchone()),likes=c.execute('SELECT count(*) FROM likes WHERE pid=?',(pid,)).fetchone()[0],followed=bool(c.execute('SELECT 1 FROM follows WHERE uid=? AND target=?',(uid,p['uid'])).fetchone()),comments=[dict(x) for x in c.execute('SELECT users.name,comments.body FROM comments JOIN users ON users.id=comments.uid WHERE pid=? ORDER BY ts LIMIT 100',(pid,))]))
                return reply(200,{'posts':rows})
            if action=='post':
                title=d.get('title','').strip(); body=d.get('body','').strip(); image=d.get('image','')
                if not 0<len(title)<=60 or not 0<len(body)<=1000 or not isinstance(image,str) or len(image)>6000000 or (image and not re.fullmatch(r'data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+',image)): raise ValueError('게시글 또는 사진 형식 오류')
                c.execute('INSERT INTO posts VALUES(?,?,?,?,?,?)',(secrets.token_hex(16),uid,title,body,image,time.time_ns()))
            else:
                pid=d.get('id'); p=c.execute('SELECT * FROM posts WHERE id=?',(pid,)).fetchone()
                if not p: return reply(404,{'error':'게시글 없음'})
                if action=='delete':
                    if p['uid']!=uid: return reply(403,{'error':'작성자만 삭제 가능'})
                    for table in ('likes','comments'): c.execute('DELETE FROM '+table+' WHERE pid=?',(pid,))
                    c.execute('DELETE FROM posts WHERE id=?',(pid,))
                elif action in ('like','follow'):
                    table,key,target=('likes','pid',pid) if action=='like' else ('follows','target',p['uid'])
                    if action=='follow' and target==uid: raise ValueError('자기 자신 팔로우 불가')
                    if c.execute(f'SELECT 1 FROM {table} WHERE uid=? AND {key}=?',(uid,target)).fetchone(): c.execute(f'DELETE FROM {table} WHERE uid=? AND {key}=?',(uid,target))
                    else: c.execute(f'INSERT INTO {table} VALUES(?,?)',(uid,target))
                elif action=='comment':
                    body=d.get('body','').strip()
                    if not 0<len(body)<=300: raise ValueError('댓글 1~300자')
                    c.execute('INSERT INTO comments VALUES(?,?,?,?,?)',(secrets.token_hex(16),uid,pid,body,time.time_ns()))
                else: return reply(404,{'error':'Not found'})
            c.commit(); return reply(200,{})
    except (ValueError,TypeError,AttributeError) as e: return reply(400,{'error':'입력 형식을 확인하세요'})
    except Exception: return reply(500,{'error':'계정 서버 오류'})
