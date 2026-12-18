#!/usr/bin/env python3
"""Fruit Splash research server — Python standard library only."""
import argparse, csv, math, hashlib, hmac, io, json, os, re, secrets, sqlite3, time, uuid, zipfile
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
ROOT=Path(__file__).resolve().parent
FILES={'/':'portal.html','/admin':'admin.html','/portal.js':'portal.js','/admin.js':'admin.js','/sync.js':'sync.js','/theme.css':'theme.css','/game':'game.html','/sus.js':'sus.js'}
VERSION='hci-final-3.0'; FAM_VERSION='fruit-mouse-1'; MAX_BYTES=16*1024*1024
DB=None; ADMIN=None; SECURE=False; MIN_VALID=30

def stamp(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds')
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def db():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c

def init():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''CREATE TABLE IF NOT EXISTS participants(id TEXT PRIMARY KEY,code_hash TEXT UNIQUE NOT NULL,created_at TEXT NOT NULL,ack_at TEXT,familiarized_at TEXT,familiarization_version TEXT);
CREATE TABLE IF NOT EXISTS auth(token_hash TEXT PRIMARY KEY,role TEXT NOT NULL,pid TEXT REFERENCES participants(id),expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,pid TEXT NOT NULL REFERENCES participants(id),created_at TEXT NOT NULL,launched_at TEXT,last_saved_at TEXT,status TEXT NOT NULL DEFAULT 'in_progress',revision INTEGER NOT NULL DEFAULT 0,payload TEXT NOT NULL DEFAULT '{}',ended_at TEXT);
CREATE INDEX IF NOT EXISTS session_pid ON sessions(pid);
CREATE TABLE IF NOT EXISTS study_surveys(pid TEXT PRIMARY KEY REFERENCES participants(id),unlocked_at TEXT NOT NULL,submitted_at TEXT,status TEXT NOT NULL DEFAULT 'pending',payload TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS personal_baselines(pid TEXT PRIMARY KEY REFERENCES participants(id),session_id TEXT NOT NULL REFERENCES sessions(id),created_at TEXT NOT NULL,payload TEXT NOT NULL);''')
        if 'setup_mode' not in {r['name'] for r in c.execute('PRAGMA table_info(sessions)')}: c.execute('ALTER TABLE sessions ADD COLUMN setup_mode INTEGER NOT NULL DEFAULT 0')
        if 'resolved_by_admin' not in {r['name'] for r in c.execute('PRAGMA table_info(sessions)')}: c.execute('ALTER TABLE sessions ADD COLUMN resolved_by_admin INTEGER NOT NULL DEFAULT 0')
        c.execute('CREATE TABLE IF NOT EXISTS late_checkpoints(session_id TEXT NOT NULL REFERENCES sessions(id),revision INTEGER NOT NULL,received_at TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(session_id,revision))')

def valid_rt(v): return type(v) in (int,float) and math.isfinite(v) and v>=100
def valid_number(v): return type(v) in (int,float) and math.isfinite(v)
def daily_sleep(c,pid):
    out={}
    for s in c.execute("SELECT payload FROM sessions WHERE pid=? AND setup_mode=0 ORDER BY created_at",(pid,)):
        ctx=json.loads(s['payload']).get('session_context',{})
        day=ctx.get('local_date'); v=ctx.get('sleep_hours')
        if isinstance(day,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',day) and valid_number(v) and 0<=v<=24:out.setdefault(day,v)
    return out

def clean_session(r): return {k:r[k] for k in ('id','created_at','launched_at','last_saved_at','status','revision','ended_at','setup_mode','resolved_by_admin')}
def progress(c,pid):
    p=c.execute('SELECT * FROM participants WHERE id=?',(pid,)).fetchone()
    survey=c.execute('SELECT unlocked_at,submitted_at,status FROM study_surveys WHERE pid=?',(pid,)).fetchone()
    sessions=c.execute('SELECT * FROM sessions WHERE pid=? ORDER BY created_at DESC',(pid,)).fetchall()
    # Include known closed work intervals, including interrupted sessions; never infer active elapsed time.
    work_ms=0
    for s in sessions:
        if not s['setup_mode']:
            snap=json.loads(s['payload'])
            if snap.get('build_version')==VERSION:
                work_ms+=sum(w['duration_ms'] for w in snap.get('work_session',[]) if w.get('interval_id') is not None and valid_number(w.get('duration_ms')) and w['duration_ms']>=0 and w.get('interval_status')=='completed')
    return {'id':pid,'ack_at':p['ack_at'],'familiarized_at':p['familiarized_at'] if p['familiarization_version']==FAM_VERSION else None,'sessions':[clean_session(r) for r in sessions],'study_sus':dict(survey) if survey else None,'completed_work_ms':work_ms,'baseline_ready':bool(c.execute('SELECT 1 FROM personal_baselines WHERE pid=?',(pid,)).fetchone())}

def validated_baseline(sid,snap):
    ctx=snap.get('baseline_context',{})
    ensure(valid_number(ctx.get('sleep_hours')) and 0<=ctx['sleep_hours']<=24 and isinstance(ctx.get('wake_time'),str) and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',ctx['wake_time']) and type(ctx.get('alertness_rating')) is int and 1<=ctx['alertness_rating']<=5,400,'Complete all baseline context questions.')
    ids=snap.get('baseline_accepted',[])
    ensure(isinstance(ids,list) and len(ids)==2 and len(set(ids))==2,400,'Two accepted baseline rounds are required.')
    ensure(any(r.get('completed') is True and r.get('actual_duration_ms',0)>=30000 and r.get('hits',0)>=1 and r.get('interruptions',1)==0 for r in snap['familiarization']) or snap.get('initial_familiarization_complete') is True,400,'Complete familiarization first.')
    hits=[]
    for i,rid in enumerate(ids,1):
        run=next((r for r in snap['runs'] if r.get('run_id')==rid and r.get('phase')=='baseline' and r.get('run_status')=='completed'),None)
        ensure(run and run.get('baseline_round')==i and run.get('actual_duration_ms',0)>=180000,400,'Complete both three-minute baseline rounds.')
        events=[e for e in snap['events'] if e.get('run_id')==rid]
        ensure(not any(e.get('type') in ('hidden','window_blur','resize','placement_unavailable') for e in events),400,'Interrupted baseline round must be repeated.')
        rows=[t for t in snap['trials'] if t.get('run_id')==rid and t.get('status')=='hit' and valid_rt(t.get('rt_ms'))]
        ensure(len(rows)>=MIN_VALID,400,'Baseline has insufficient valid responses.')
        hits.extend(rows)
    # The reference needs only valid RTs; detailed original trials remain in setup snapshot.
    return {'phase':'pooled','run_id':sid+'-personal','trials':[{'status':'hit','rt_ms':t['rt_ms']} for t in hits],'events':[], 'duration_ms':360000,'actual_duration_ms':360000,'source_run_ids':ids,'context':snap.get('baseline_context',{})}

class Error(Exception):
    def __init__(self,status,message): self.status=status; self.message=message

def ensure(b,status,message):
    if not b: raise Error(status,message)
def csv_bytes(rows, fallback):
    keys=list(dict.fromkeys([*fallback,*(k for r in rows for k in r)])); f=io.StringIO(newline=''); w=csv.DictWriter(f,keys); w.writeheader()
    def cell(v):
        if isinstance(v,(dict,list)): return json.dumps(v,ensure_ascii=False)
        if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')): return "'"+v
        return v
    for r in rows: w.writerow({k:cell(v) for k,v in r.items()})
    return f.getvalue().encode('utf-8-sig')

def export_legacy(c):
    participants=[dict(r) for r in c.execute('SELECT id AS participant_id,created_at,ack_at,familiarized_at,familiarization_version FROM participants ORDER BY id')]
    sessions=[]; tables={k:[] for k in ('trials','events','summary','fitts','work_session','sus','familiarization','runs')}; raw=[]
    for s in c.execute('SELECT * FROM sessions ORDER BY pid,created_at'):
        d=json.loads(s['payload']); meta={'participant_id':s['pid'],'session_id':s['id'],'session_status':s['status'],'build_version':d.get('build_version','research-1.0')}
        sessions.append({**meta,**{k:v for k,v in clean_session(s).items() if k!='id'},'screen':d.get('screen'),'mode':d.get('mode'),'initial_familiarization_complete':d.get('initial_familiarization_complete'),'device_json':d.get('device')})
        raw.append({**meta,'snapshot':d})
        for key in ('trials','events','summary','fitts','work_session','sus','familiarization','runs'):
            for r in d.get(key,[]):
                tables[key].append({**r,**meta,**({'survey_scope':'legacy_session'} if key=='sus' else {})})
    for p in participants:
        su=c.execute('SELECT * FROM study_surveys WHERE pid=?',(p['participant_id'],)).fetchone()
        p.update(study_end_at=su['unlocked_at'] if su else None,study_sus_status=su['status'] if su else 'locked',study_sus_submitted_at=su['submitted_at'] if su else None)
        if su and su['status']!='pending':
            tables['sus'].append({'participant_id':p['participant_id'],'session_id':None,'session_status':None,'build_version':VERSION,'survey_scope':'study_end','status':su['status'],'submitted_at':su['submitted_at'],**json.loads(su['payload'])})
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('participants.csv',csv_bytes(participants,['participant_id','created_at','ack_at','familiarized_at','familiarization_version']))
        z.writestr('sessions.csv',csv_bytes(sessions,['participant_id','session_id','session_status']))
        for key,rows in tables.items(): z.writestr('fruit_'+key+'.csv',csv_bytes(rows,['participant_id','session_id','session_status','build_version']))
        z.writestr('snapshots.json',json.dumps(raw,ensure_ascii=False,indent=2))
        z.writestr('late_checkpoints.json',json.dumps([{**dict(r),'payload':json.loads(r['payload'])} for r in c.execute('SELECT * FROM late_checkpoints ORDER BY received_at')],ensure_ascii=False,indent=2))
    return out.getvalue()

def export(c):
    from analysis_export import build_export
    return build_export(c,csv_bytes,export_legacy,VERSION,MIN_VALID)

class Handler(BaseHTTPRequestHandler):
    server_version='FruitSplash/1.1'
    def log_message(self,fmt,*args):
        # Never log credentials, cookies or query strings.
        print(f'{self.command} {urlsplit(self.path).path} {args[1] if len(args)>1 else ""}',flush=True)
    def reply(self,status,body,ctype='application/json; charset=utf-8',cookie=None,extra=None):
        if isinstance(body,dict): body=json.dumps(body,ensure_ascii=False,allow_nan=False).encode()
        elif isinstance(body,str): body=body.encode()
        self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie is not None: self.send_header('Set-Cookie',cookie)
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def auth(self,c,role=None):
        try: token=SimpleCookie(self.headers.get('Cookie','')).get('fs_auth'); token=token.value if token else ''
        except Exception: token=''
        a=c.execute('SELECT * FROM auth WHERE token_hash=? AND expires>?',(digest(token),time.time())).fetchone()
        ensure(a and (role is None or a['role']==role),401,'Please sign in again.'); return a
    def cookie(self,token,max_age):return f'fs_auth={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}'+('; Secure' if SECURE else '')
    def login(self,c,role,pid=None):
        token=secrets.token_urlsafe(32); ttl=86400*7 if role=='participant' else 86400
        c.execute('DELETE FROM auth WHERE expires<?',(time.time(),)); c.execute('INSERT INTO auth VALUES(?,?,?,?)',(digest(token),role,pid,time.time()+ttl)); c.commit(); self.reply(200,{'role':role,'participant_id':pid},cookie=self.cookie(token,ttl))
    def body(self):
        try:
            n=int(self.headers.get('Content-Length','0')); ensure(0<n<=MAX_BYTES,413,'Invalid request size.'); ensure(self.headers.get('Content-Type','').startswith('application/json'),415,'JSON required.'); d=json.loads(self.rfile.read(n)); ensure(isinstance(d,dict),400,'Invalid JSON object.'); return d
        except (ValueError,UnicodeError): raise Error(400,'Invalid JSON.')
    def do_GET(self): self.dispatch(False)
    def do_POST(self): self.dispatch(True)
    def dispatch(self,post):
        path=urlsplit(self.path).path
        try:
            with db() as c:
                if not post:
                    if path in FILES:
                        if path=='/game': self.auth(c,'participant')
                        f=ROOT/'static'/FILES[path]; typ='text/html' if f.suffix=='.html' else 'text/css' if f.suffix=='.css' else 'application/javascript'; return self.reply(200,f.read_bytes(),typ+'; charset=utf-8')
                    if path=='/api/me':
                        a=self.auth(c); return self.reply(200,{'role':a['role'],**(progress(c,a['pid']) if a['role']=='participant' else {})})
                    if path=='/api/admin/overview':
                        self.auth(c,'admin'); ps=[]
                        for p in c.execute('SELECT * FROM participants ORDER BY id'):
                            x=progress(c,p['id']); x['created_at']=p['created_at']; ps.append(x)
                        return self.reply(200,{'participants':ps})
                    if path=='/api/admin/export':
                        self.auth(c,'admin'); return self.reply(200,export(c),'application/zip',extra={'Content-Disposition':'attachment; filename="FruitSplash_combined_data.zip"'})
                    raise Error(404,'Not found.')
                # Same-origin browser requests only (CSRF protection); JSON cannot be submitted by ordinary cross-site forms.
                origin=self.headers.get('Origin'); host=self.headers.get('Host',''); ensure(not origin or urlsplit(origin).netloc==host,403,'Cross-origin request refused.'); ensure(self.headers.get('Sec-Fetch-Site')!='cross-site',403,'Cross-site request refused.')
                d=self.body()
                if path=='/api/login':
                    code=str(d.get('code','')).strip().upper(); p=c.execute('SELECT id FROM participants WHERE code_hash=?',(digest(code),)).fetchone(); ensure(p,401,'Access code not recognized.'); return self.login(c,'participant',p['id'])
                if path=='/api/admin/login':
                    ensure(hmac.compare_digest(str(d.get('password','')).encode(),ADMIN.encode()),401,'Invalid password.'); return self.login(c,'admin')
                if path=='/api/logout':
                    a=self.auth(c); c.execute('DELETE FROM auth WHERE token_hash=?',(a['token_hash'],)); c.commit(); return self.reply(200,{'ok':True},cookie=self.cookie('',0))
                if path=='/api/admin/create':
                    self.auth(c,'admin'); pid=str(d.get('id','')).strip().upper(); ensure(re.fullmatch(r'[A-Z0-9_-]{1,24}',pid),400,'Use a pseudonymous ID (e.g. P001).'); code=secrets.token_hex(16).upper(); c.execute('BEGIN IMMEDIATE'); ensure(not c.execute('SELECT 1 FROM participants WHERE id=?',(pid,)).fetchone(),409,'ID already exists.'); c.execute('INSERT INTO participants(id,code_hash,created_at) VALUES(?,?,?)',(pid,digest(code),stamp())); c.commit(); return self.reply(200,{'id':pid,'code':code})
                if path=='/api/admin/resolve-sessions':
                    self.auth(c,'admin'); pid=str(d.get('id','')); c.execute('BEGIN IMMEDIATE')
                    ensure(c.execute('SELECT 1 FROM participants WHERE id=?',(pid,)).fetchone(),404,'Participant not found.')
                    c.execute("UPDATE sessions SET status='interrupted',ended_at=?,resolved_by_admin=1 WHERE pid=? AND status='in_progress'",(stamp(),pid)); c.commit(); return self.reply(200,progress(c,pid))
                if path=='/api/admin/end-study':
                    self.auth(c,'admin'); pid=str(d.get('id','')); c.execute('BEGIN IMMEDIATE')
                    ensure(c.execute('SELECT 1 FROM participants WHERE id=?',(pid,)).fetchone(),404,'Participant not found.')
                    ensure(not c.execute("SELECT 1 FROM sessions WHERE pid=? AND status='in_progress'",(pid,)).fetchone(),409,'Participant must finish or resolve unfinished sessions first.')
                    ensure(progress(c,pid)['completed_work_ms']>=21600000 or d.get('confirm_early') is True,409,'Confirm ending before six recorded work hours.')
                    c.execute('INSERT OR IGNORE INTO study_surveys(pid,unlocked_at) VALUES(?,?)',(pid,stamp())); c.commit(); return self.reply(200,progress(c,pid))
                a=self.auth(c,'participant'); pid=a['pid']
                if path=='/api/study-sus':
                    c.execute('BEGIN IMMEDIATE'); su=c.execute('SELECT * FROM study_surveys WHERE pid=?',(pid,)).fetchone()
                    ensure(su,403,'The study-end questionnaire is not available yet.')
                    # Idempotent on a lost acknowledgment; never overwrite a submitted response.
                    if su['status']!='pending': c.commit(); return self.reply(200,progress(c,pid))
                    vals=d.get('responses'); declined=d.get('declined') is True
                    ensure(not declined and isinstance(vals,list) and len(vals)==10 and all(type(v) is int and 1<=v<=5 for v in vals),400,'Please answer all ten questions.')
                    payload={'sus_'+str(i+1):v for i,v in enumerate(vals or [None]*10)}
                    payload['sus_score']=None if declined else 2.5*sum(v-1 if i%2==0 else 5-v for i,v in enumerate(vals))
                    c.execute('UPDATE study_surveys SET submitted_at=?,status=?,payload=? WHERE pid=?',(stamp(),'declined' if declined else 'completed',json.dumps(payload),pid)); c.commit(); return self.reply(200,progress(c,pid))
                if path=='/api/ack':
                    ensure(d.get('accepted') is True,400,'Acknowledgment required.'); c.execute('UPDATE participants SET ack_at=COALESCE(ack_at,?) WHERE id=?',(stamp(),pid)); c.commit(); return self.reply(200,progress(c,pid))
                if path=='/api/start':
                    c.execute('BEGIN IMMEDIATE'); ensure(progress(c,pid)['ack_at'],403,'Study acknowledgment required.'); ensure(not c.execute('SELECT 1 FROM study_surveys WHERE pid=?',(pid,)).fetchone(),409,'Your study period has ended.'); active=c.execute("SELECT id FROM sessions WHERE pid=? AND status='in_progress'",(pid,)).fetchall(); ensure(not active or d.get('replace_unfinished') is True,409,'An unfinished session exists.'); c.execute("UPDATE sessions SET status='interrupted',ended_at=? WHERE pid=? AND status='in_progress'",(stamp(),pid)); sid=str(uuid.uuid4()); setup=not progress(c,pid)['baseline_ready']; c.execute('INSERT INTO sessions(id,pid,created_at,setup_mode,payload) VALUES(?,?,?,?,?)',(sid,pid,stamp(),int(setup),json.dumps({'build_version':VERSION}))); c.commit(); return self.reply(200,{'session_id':sid})
                sid=str(d.get('session_id','')); c.execute('BEGIN IMMEDIATE'); s=c.execute('SELECT * FROM sessions WHERE id=? AND pid=?',(sid,pid)).fetchone(); ensure(s,404,'Session not found.')
                if path=='/api/launch':
                    ensure(s['status']=='in_progress' and s['launched_at'] is None,409,'This session has already been opened. Return to the dashboard to start a new session.'); c.execute('UPDATE sessions SET launched_at=? WHERE id=?',(stamp(),sid)); c.commit(); b=c.execute('SELECT payload FROM personal_baselines WHERE pid=?',(pid,)).fetchone(); return self.reply(200,{'id':pid,'session_id':sid,'setup_mode':bool(s['setup_mode']),'baseline':json.loads(b['payload']) if b and not s['setup_mode'] else None,'min_valid_responses':MIN_VALID,'daily_sleep':daily_sleep(c,pid),'familiarized':bool(progress(c,pid)['familiarized_at']),'version':VERSION})
                if path=='/api/save':
                    ensure(s['launched_at'],409,'Session not launched.'); rev=d.get('revision'); snap=d.get('snapshot'); ensure(type(rev) is int and rev>0 and isinstance(snap,dict),400,'Invalid checkpoint.'); ensure(snap.get('session_id')==sid,400,'Session mismatch.'); ensure(snap.get('status') in ('in_progress','completed','interrupted'),400,'Invalid status.'); ensure(all(isinstance(snap.get(k),list) and all(isinstance(r,dict) for r in snap[k]) for k in ('trials','events','summary','fitts','work_session','sus','familiarization','runs')),400,'Invalid dataset.');
                    ensure(snap.get('build_version')==VERSION,409,'Use the current study version.')
                    if s['status']=='interrupted' or c.execute('SELECT 1 FROM study_surveys WHERE pid=?',(pid,)).fetchone():
                        if rev>s['revision']:
                            c.execute('INSERT OR IGNORE INTO late_checkpoints VALUES(?,?,?,?)',(sid,rev,stamp(),json.dumps(snap,ensure_ascii=False,allow_nan=False)))
                        c.commit(); return self.reply(200,{'saved_revision':max(rev,s['revision']),'closed_by_admin':True})
                    if rev<=s['revision']: c.commit(); return self.reply(200,{'saved_revision':s['revision'],'familiarized':bool(progress(c,pid)['familiarized_at'])})
                    ensure(not snap['sus'] or snap['sus']==json.loads(s['payload']).get('sus',[]),400,'Session questionnaires are no longer accepted; study-end SUS is collected separately.')
                    if not s['setup_mode'] and snap['status']=='completed':
                        ctx=snap.get('session_context',{}); end=snap.get('session_end',{})
                        ensure(isinstance(ctx.get('work_goal'),str) and bool(ctx['work_goal'].strip()) and type(ctx.get('planned_session_min')) is int and ctx['planned_session_min']>0 and valid_number(ctx.get('sleep_hours')) and 0<=ctx['sleep_hours']<=24 and type(ctx.get('alertness_rating')) is int and 1<=ctx['alertness_rating']<=5,400,'Complete the required work session questions.')
                        ensure(end.get('goal_completion') in ('Fully accomplished','Partially accomplished','Not accomplished','My goal changed'),400,'Complete the goal question.')
                    if s['setup_mode'] and snap['status']=='completed' and s['status']=='in_progress':
                        ensure(not snap.get('initial_familiarization_complete') or bool(progress(c,pid)['familiarized_at']),400,'Practice has not been verified.'); reference=validated_baseline(sid,snap); c.execute('INSERT OR IGNORE INTO personal_baselines VALUES(?,?,?,?)',(pid,sid,stamp(),json.dumps(reference,allow_nan=False)))
                    # A closed/interrupted session cannot be resurrected by delayed sync. Preserve its late data.
                    status=snap['status'] if s['status']=='in_progress' else s['status']; status='completed' if s['status']=='completed' else status
                    valid_practice=any(r.get('completed') is True and r.get('actual_duration_ms',0)>=30000 and r.get('hits',0)>=1 and r.get('interruptions',1)==0 for r in snap['familiarization']);
                    if valid_practice: c.execute('UPDATE participants SET familiarized_at=CASE WHEN familiarization_version=? THEN COALESCE(familiarized_at,?) ELSE ? END,familiarization_version=? WHERE id=?',(FAM_VERSION,stamp(),stamp(),FAM_VERSION,pid))
                    c.execute('UPDATE sessions SET revision=?,payload=?,last_saved_at=?,status=?,ended_at=CASE WHEN ?!=\'in_progress\' THEN COALESCE(ended_at,?) ELSE ended_at END WHERE id=?',(rev,json.dumps(snap,ensure_ascii=False,allow_nan=False),stamp(),status,status,stamp(),sid)); c.commit(); return self.reply(200,{'saved_revision':rev,'familiarized':bool(progress(c,pid)['familiarized_at'])})
                raise Error(404,'Not found.')
        except Error as e:self.reply(e.status,{'error':e.message})
        except (ValueError,TypeError,OverflowError):self.reply(400,{'error':'Invalid request data.'})
        except Exception as e:
            print(type(e).__name__,str(e),flush=True); self.reply(500,{'error':'Server could not save the request. Retry without closing the page.'})

def main():
    global DB,ADMIN,SECURE,MIN_VALID
    p=argparse.ArgumentParser(); p.add_argument('--host',default='127.0.0.1'); p.add_argument('--port',type=int,default=int(os.environ.get('PORT','8000'))); p.add_argument('--data-dir',default=os.environ.get('FRUIT_DATA_DIR',str(ROOT/'private_data'))); p.add_argument('--secure-cookies',action='store_true'); p.add_argument('--min-valid-trials',type=int,choices=[30],default=30,help='Fixed main-study protocol: 30 valid responses.'); args=p.parse_args(); SECURE=args.secure_cookies or os.environ.get('FRUIT_SECURE_COOKIES')=='1'; MIN_VALID=args.min_valid_trials;
    if MIN_VALID<1: p.error('Minimum valid trials must be positive.')
    os.umask(0o077); folder=Path(args.data_dir); folder.mkdir(parents=True,exist_ok=True); DB=folder/'study.sqlite3'; pwfile=folder/'admin_secret.txt'; ADMIN=os.environ.get('FRUIT_ADMIN_PASSWORD')
    if not ADMIN:
        if not pwfile.exists(): pwfile.write_text(secrets.token_urlsafe(24))
        ADMIN=pwfile.read_text().strip(); print('Researcher password is stored in',pwfile,flush=True)
    if len(ADMIN)<16: p.error('Use a researcher password of at least 16 characters.')
    init(); print(f'Fruit Splash: http://{args.host}:{args.port}/  |  Researcher: /admin',flush=True); ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()
if __name__=='__main__': main()
