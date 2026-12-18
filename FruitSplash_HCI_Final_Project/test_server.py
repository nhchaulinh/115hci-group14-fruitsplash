"""Synthetic endpoint tests; no actual participant data. Run: python3 test_server.py"""
import csv, io, json, os, subprocess, sys, tempfile, time, unittest, zipfile, socket
from pathlib import Path
from urllib.request import build_opener, HTTPCookieProcessor, Request
from urllib.error import HTTPError
from http.cookiejar import CookieJar
ROOT=Path(__file__).resolve().parent
PASSWORD='Synthetic-test-password-only-12345'
class Client:
    def __init__(self,base): self.base=base; self.opener=build_opener(HTTPCookieProcessor(CookieJar()))
    def call(self,path,data=None):
        req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'} if data is not None else {})
        try:
            with self.opener.open(req,timeout=5) as r:
                b=r.read(); return r.status,json.loads(b) if r.headers.get('Content-Type','').startswith('application/json') else b
        except HTTPError as e:return e.code,json.loads(e.read())

def snap(sid,**kw):
    return {'session_id':sid,'build_version':'hci-final-3.0','status':'in_progress','screen':'baselineIntro','mode':'ready','initial_familiarization_complete':False,**{k:[] for k in ('trials','events','summary','fitts','work_session','sus','familiarization','runs')},**kw}
class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); sock=socket.socket();sock.bind(('127.0.0.1',0)); self.port=sock.getsockname()[1];sock.close();self.base=f'http://127.0.0.1:{self.port}';self.start()
    def start(self):
        self.proc=subprocess.Popen([sys.executable,str(ROOT/'server.py'),'--port',str(self.port),'--data-dir',self.tmp.name],env={**os.environ,'FRUIT_ADMIN_PASSWORD':PASSWORD},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                if Client(self.base).call('/')[0]==200:break
            except OSError:time.sleep(.05)
        else:raise RuntimeError('Server not ready')
    def stop(self):self.proc.terminate();self.proc.wait(timeout=5)
    def tearDown(self):self.stop();self.tmp.cleanup()
    def test_workflow(self):
        admin=Client(self.base);a=Client(self.base);b=Client(self.base)
        self.assertEqual(a.call('/api/admin/export')[0],401)
        self.assertEqual(admin.call('/api/admin/login',{'password':PASSWORD})[0],200)
        ca=admin.call('/api/admin/create',{'id':'P001'})[1]['code'];cb=admin.call('/api/admin/create',{'id':'P002'})[1]['code']
        self.assertEqual(a.call('/api/login',{'code':ca})[0],200);self.assertEqual(b.call('/api/login',{'code':cb})[0],200)
        self.assertEqual(a.call('/api/start',{})[0],403);self.assertEqual(a.call('/api/ack',{'accepted':True})[0],200)
        sid=a.call('/api/start',{})[1]['session_id'];self.assertTrue(a.call('/api/launch',{'session_id':sid})[1]['setup_mode']);self.assertEqual(b.call('/api/launch',{'session_id':sid})[0],404)
        ids=['2026-12-17T09:00:00.000Z','2026-12-17T09:05:00.000Z']; vals=[500]*15+[600]*15+[700]*15+[800]*15;runs=[{'run_id':rid,'phase':'baseline','baseline_round':i+1,'run_status':'completed','actual_duration_ms':180000} for i,rid in enumerate(ids)]
        trials=[{'run_id':rid,'phase':'baseline','trial':j+1,'status':'hit','rt_ms':v} for i,rid in enumerate(ids) for j,v in enumerate(vals[30*i:30*i+30])]
        summary=[{'phase':'baseline','run_id':rid,'baseline_round':i+1,'quality_ok':True,'actual_duration_ms':180000} for i,rid in enumerate(ids)]+[{'phase':'pooled','run_id':sid+'-personal','quality_ok':True,'actual_duration_ms':360000,'mean_rt_ms':650,'mean_reciprocal_rt':sum(1000/v for v in vals)/len(vals)}]
        base=snap(sid,status='completed',build_version='hci-final-3.0',setup_mode=True,baseline_accepted=ids,baseline_context={'sleep_hours':8,'wake_time':'08:00','alertness_rating':5},familiarization=[{'completed':True,'actual_duration_ms':30000,'hits':6,'interruptions':0}],runs=runs,trials=trials,summary=summary)
        def save(client,sid,rev,data):return client.call('/api/save',{'session_id':sid,'revision':rev,'snapshot':data})
        self.assertEqual(save(a,sid,1,{**base,'baseline_accepted':ids[:1]})[0],400)
        self.assertEqual(save(a,sid,1,{**base,'events':[{'run_id':ids[0],'type':'hidden'}]})[0],400)
        self.assertEqual(save(a,sid,1,{**base,'trials':[dict(t,rt_ms=99) if i==0 else t for i,t in enumerate(trials)]})[0],400);self.assertEqual(save(a,sid,1,base)[0],200);self.assertTrue(a.call('/api/me')[1]['baseline_ready']);self.assertEqual(admin.call('/api/admin/end-study',{'id':'P001'})[0],409)
        self.stop();self.start();a=Client(self.base);a.call('/api/login',{'code':ca});self.assertTrue(a.call('/api/me')[1]['baseline_ready']);wid=a.call('/api/start',{})[1]['session_id'];launch=a.call('/api/launch',{'session_id':wid})[1];self.assertFalse(launch['setup_mode']);self.assertEqual(launch['baseline']['run_id'],sid+'-personal');self.assertEqual([x['rt_ms'] for x in launch['baseline']['trials']],vals)
        rid='2026-12-18T00:01:00.000Z';rests=[{'episode_id':1,'planned_min':3,'duration_ms':180000,'reminder_sent_at':'2026-12-18T00:07:00.000Z'},{'episode_id':1,'planned_min':2,'duration_ms':60000}];w={'interval_id':1,'start_at':'2026-12-17T23:59:00.000Z','end_at':'2026-12-18T00:01:00.000Z','duration_ms':120000,'work_ms':120000,'planned_work_min':1,'initial_work_min':2,'timer_change_count':1,'interval_status':'completed','end_reason':'fruit_break','rest_intervals_json':json.dumps(rests)}
        work=snap(wid,status='completed',build_version='hci-final-3.0',timezone='UTC',session_context={'work_goal':'Read paper','planned_session_min':120,'local_date':'2026-12-17','sleep_hours':7.5,'alertness_rating':4,'sleep_reported_this_session':True},session_end={'goal_completion':'Partially accomplished','interruption_reported':'yes','interruption_description':'Phone call'},work_session=[w],runs=[{'run_id':rid,'phase':'break','episode_id':1,'run_status':'completed','actual_duration_ms':180000}],trials=[{'run_id':rid,'phase':'break','episode_id':1,'status':'hit','trial':i+1,'rt_ms':1000} for i in range(30)]+[{'run_id':rid,'phase':'break','episode_id':1,'status':'anticipation','trial':31,'rt_ms':99}],events=[{'run_id':rid,'type':'false_start','rt_ms':99}],summary=[{'run_id':rid,'phase':'break','episode_id':1,'quality_ok':True,'actual_duration_ms':180000,'speed_decline':.25,'slow_rate_increase':.9,'recommendation':'extend','decision':'extend'}])
        self.assertEqual(save(a,wid,1,work)[0],200);self.assertEqual(save(a,wid,1,snap(wid))[0],200)
        self.assertEqual(a.call('/api/admin/export')[0],401);self.assertEqual(a.call('/api/study-sus',{'responses':[5,1]*5})[0],403);self.assertEqual(admin.call('/api/admin/end-study',{'id':'P001','confirm_early':True})[0],200);self.assertEqual(a.call('/api/start',{})[0],409);self.assertEqual(a.call('/api/study-sus',{'declined':True})[0],400);self.assertEqual(a.call('/api/study-sus',{'responses':[5,1]*5})[0],200);self.assertEqual(a.call('/api/study-sus',{'responses':[1,5]*5})[0],200)
        status,archive=admin.call('/api/admin/export');self.assertEqual(status,200)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            self.assertIsNone(z.testzip())
            def rows(n):return list(csv.DictReader(io.StringIO(z.read(n).decode('utf-8-sig'))))
            people=rows('01_participants.csv');ep=rows('02_work_break.csv');perf=rows('03_performance.csv');rt=rows('04_rt_trials.csv');person=people[0]
            self.assertEqual(len(ep),1);self.assertEqual(len(perf),4);self.assertEqual(len(rt),91);self.assertAlmostEqual(float(person['baseline_p90_ms']),800);self.assertEqual(int(person['baseline_valid_trials']),60);self.assertEqual(float(person['sus_score']),100);self.assertEqual(json.loads(person['daily_work_min_json']),{'2026-12-17':1.0,'2026-12-18':1.0});self.assertEqual(float(ep[0]['actual_extra_rest_min']),4);self.assertEqual(ep[0]['sleep_hours'],'7.5');self.assertEqual(ep[0]['session_alertness_rating'],'4');self.assertEqual(perf[-1]['valid_trials'],'30');self.assertEqual(perf[-1]['false_starts'],'1');self.assertEqual(rt[-1]['valid_trial'],'False');self.assertEqual(rt[-1]['reciprocal_rt'],'');self.assertEqual(ep[0]['rest_extension_count'],'1');self.assertEqual(ep[0]['interruption_description'],'Phone call');self.assertEqual(ep[0]['baseline_id'],sid+'-personal');self.assertNotIn(ca,z.read('raw_backup/snapshots.json').decode())

    def test_admin_resolve(self):
        admin=Client(self.base); user=Client(self.base)
        admin.call('/api/admin/login',{'password':PASSWORD})
        code=admin.call('/api/admin/create',{'id':'TEST'})[1]['code']
        user.call('/api/login',{'code':code});user.call('/api/ack',{'accepted':True})
        sid=user.call('/api/start',{})[1]['session_id']; user.call('/api/launch',{'session_id':sid})
        self.assertEqual(admin.call('/api/admin/end-study',{'id':'TEST','confirm_early':True})[0],409)
        self.assertEqual(user.call('/api/admin/resolve-sessions',{'id':'TEST'})[0],401)
        self.assertEqual(admin.call('/api/admin/resolve-sessions',{'id':'TEST'})[0],200)
        late=user.call('/api/save',{'session_id':sid,'revision':1,'snapshot':snap(sid)})
        self.assertTrue(late[1]['closed_by_admin'])
        self.assertEqual(user.call('/api/me')[1]['sessions'][0]['status'],'interrupted')
        self.assertEqual(admin.call('/api/admin/end-study',{'id':'TEST','confirm_early':True})[0],200)
        self.assertEqual(user.call('/api/start',{})[0],409)
        with zipfile.ZipFile(io.BytesIO(admin.call('/api/admin/export')[1])) as z:
            self.assertEqual(len(json.loads(z.read('raw_backup/late_checkpoints.json'))),1)

if __name__=='__main__':unittest.main(verbosity=2)
