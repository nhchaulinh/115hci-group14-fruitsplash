"""Researcher-only export. Derived rows never overwrite original snapshots."""
import io, json, zipfile, math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from collections import defaultdict

def number(v): return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
def dt(v):
    try:return datetime.fromisoformat(v.replace('Z','+00:00'))
    except (ValueError,TypeError,AttributeError):return None
def minute(v):return v/60000 if number(v) else None
def percent(v):return v*100 if number(v) else None
def total(rows,key):return sum(r.get(key) or 0 for r in rows if number(r.get(key)))
def zone(d):
    try:return ZoneInfo(d.get('timezone') or 'UTC')
    except Exception:return timezone.utc
def day_parts(start,end,tz):
    a,b=dt(start),dt(end)
    if not a or not b or b<=a:return []
    out=[]
    while a<b:
        day=a.astimezone(tz).date(); boundary=datetime.combine(day+timedelta(days=1),datetime.min.time(),tz).astimezone(timezone.utc); stop=min(b,boundary)
        out.append((day.isoformat(),(stop-a).total_seconds()/60));a=stop
    return out

def build_export(c,csv_bytes,legacy,version,min_valid):
    people=[]; episodes=[]; performance=[]; trial_data=[]
    for p in c.execute('SELECT * FROM participants ORDER BY id'):
        pid=p['id']; sess=list(c.execute('SELECT * FROM sessions WHERE pid=? ORDER BY created_at',(pid,))); baseline=c.execute('SELECT * FROM personal_baselines WHERE pid=?',(pid,)).fetchone(); su=c.execute('SELECT * FROM study_surveys WHERE pid=?',(pid,)).fetchone()
        bs=json.loads(baseline['payload']) if baseline else {}; bid=bs.get('run_id'); base_context=bs.get('context',{}); base_summary={}; daily=defaultdict(float); all_days=set(); ep_start=len(episodes); perf_start=len(performance); work_sessions=[]
        # Study day is elapsed local calendar day relative to first recorded work interval; Day 0 is setup.
        first=None
        for ss in sess:
            if ss['setup_mode']:continue
            d=json.loads(ss['payload']); tz=zone(d)
            if d.get('build_version')!=version:continue
            for w in d.get('work_session',[]):
                t=dt(w.get('start_at'))
                if t:
                    date=t.astimezone(tz).date(); first=min(first,date) if first else date
        def study_day(v,tz,setup=False):
            t=dt(v);return 0 if setup else (t.astimezone(tz).date()-first).days+1 if t and first else None
        for ss in sess:
            sid=ss['id'];d=json.loads(ss['payload']);tz=zone(d);setup=bool(ss['setup_mode']); status=ss['status']; build=d.get('build_version'); is_new=build==version
            if not setup and is_new:work_sessions.append(ss)
            runs={r.get('run_id'):r for r in d.get('runs',[])}; summaries={r.get('run_id'):r for r in d.get('summary',[])}; accepted=set(bs.get('source_run_ids',[]))
            trials=defaultdict(list); events=defaultdict(list)
            for t in d.get('trials',[]):trials[t.get('run_id')].append(t)
            for e in d.get('events',[]):events[e.get('run_id')].append(e)
            runids=list(dict.fromkeys([*runs,*summaries,*trials])); work_rows=[w for w in d.get('work_session',[]) if w.get('interval_id') is not None]; w_by_id={w['interval_id']:w for w in work_rows}; run_by_ep={}
            for rid in runids:
                r=runs.get(rid,{}); m=summaries.get(rid,{}); phase=r.get('phase',m.get('phase')); ep=r.get('episode_id',m.get('episode_id')); rows=trials[rid]; ev=events[rid]
                if phase=='practice':continue # raw backup retains practice
                if phase=='break' and ep is not None:run_by_ep[ep]=rid
                typ=('Pooled baseline' if phase=='pooled' else f"Baseline {r.get('baseline_round') or m.get('baseline_round') or '?'}" if phase=='baseline' else 'Fruit Break' if phase=='break' else phase)
                if phase=='pooled':rows=[t for aid in bs.get('source_run_ids',[]) for t in trials[aid]];ev=[e for aid in bs.get('source_run_ids',[]) for e in events[aid]]
                threshold=m.get('personal_threshold_ms'); ref_threshold=None
                # Derive fixed P90 from the saved reference, including accepted Day 0 trials.
                rt=sorted(t['rt_ms'] for t in bs.get('trials',[]) if number(t.get('rt_ms')) and t['rt_ms']>=(100 if is_new else 0.000000001))
                if rt:
                    j=(len(rt)-1)*.9; lo=math.floor(j); hi=math.ceil(j);ref_threshold=rt[lo]+(rt[hi]-rt[lo])*(j-lo)
                if is_new and ref_threshold is not None:threshold=ref_threshold
                hit=[t for t in rows if t.get('status')=='hit' and number(t.get('rt_ms')) and t['rt_ms']>=(100 if is_new else 0.000000001)]; slow=sum(t['rt_ms']>threshold for t in hit) if number(threshold) else None
                valid=m.get('quality_ok'); q='Valid' if valid is True else 'Invalid' if valid is False else 'Partial';
                if r.get('run_status')=='partial':q='Partial'
                meta={'participant_id':pid,'study_day':study_day(rid,tz,setup),'session_id':sid,'episode_id':f'{sid}:{ep}' if ep is not None else None,'assessment_id':rid,'baseline_id':bid if is_new else m.get('reference_run_id'),'assessment_type':typ,'build_version':build,'session_status':status}
                rec={**meta,'assessment_start':None if phase=='pooled' else rid,'assessment_duration_sec':(m.get('actual_duration_ms',r.get('actual_duration_ms'))/1000 if number(m.get('actual_duration_ms',r.get('actual_duration_ms'))) else None),'total_trials':len(rows),'valid_trials':len(hit),'misses':sum(t.get('status')=='timeout' for t in rows),'false_starts':sum(e.get('type')=='false_start' for e in ev),'interruptions':sum(e.get('type') in ('hidden','window_blur','resize','placement_unavailable') for e in ev),'quality_status':q,'invalid_reason':m.get('quality_reasons'),'baseline_accepted':rid in accepted if phase=='baseline' else None,'mean_rt_ms':m.get('mean_rt_ms'),'mean_reciprocal_rt':m.get('mean_reciprocal_rt'),'mean_reciprocal_rt_no_lapses':m.get('mean_reciprocal_rt500'),'fastest_10pct_reciprocal_rt':m.get('fastest_10'),'slowest_10pct_reciprocal_rt':m.get('slowest_10'),'rt_variability':m.get('reciprocal_variability'),'false_rt_percent':m.get('false_rt_percent'),'conventional_lapses':m.get('lapses_over_500'),'assessment_p90_ms':None,'personal_p90_ms':threshold,'personal_mean_reciprocal_within_threshold':(sum(1000/t['rt_ms'] for t in hit if t['rt_ms']<=threshold)/sum(t['rt_ms']<=threshold for t in hit)) if number(threshold) and any(t['rt_ms']<=threshold for t in hit) else None,'personal_slow_count':slow,'personal_slow_rate_pct':100*slow/len(hit) if slow is not None and hit else None,'speed_change_pct':-100*m['speed_decline'] if number(m.get('speed_decline')) else None,'slow_rate_change_pp':percent(m.get('slow_rate_increase')),'recommendation':m.get('recommendation') if phase=='break' else None,'decision':m.get('decision') if phase=='break' else None,'min_valid_trials_rule':d.get('min_valid_trials_rule',min_valid) if is_new else None}
                if hit:
                    a=sorted(t['rt_ms'] for t in hit); j=(len(a)-1)*.9;lo=math.floor(j);hi=math.ceil(j);rec['assessment_p90_ms']=a[lo]+(a[hi]-a[lo])*(j-lo)
                # Preserve actual seven Assignment 3 scores, not invented error composite.
                rec['total_errors']=rec['false_starts']+rec['misses'] # separate from conventional lapses; explicitly documented
                performance.append(rec)
                if rid==bid:base_summary=rec
                if phase=='pooled':continue # don't duplicate individual RTs
                for t in rows:
                    rt=t.get('rt_ms'); valid_hit=t.get('status')=='hit' and number(rt) and rt>=(100 if is_new else 0.000000001)
                    trial_data.append({**meta,'trial_number':t.get('trial'),'stimulus_onset_ms':t.get('onset_ms'),'isi_ms':t.get('actual_isi_ms'),'planned_isi_ms':t.get('planned_isi_ms'),'rt_ms':rt,'reciprocal_rt':1000/rt if valid_hit else None,'movement_onset_ms':t.get('movement_initiation_ms'),'movement_time_ms':t.get('movement_time_ms'),'target_width_px':t.get('width_px'),'target_distance_px':t.get('distance_px'),'index_of_difficulty':t.get('fitts_id'),'fruit':t.get('fruit'),'off_target_clicks':t.get('off_target_clicks'),'trial_status':t.get('status'),'conventional_lapse':rt>500 if valid_hit else None,'personal_p90_ms':threshold,'personal_slow_response':rt>threshold if valid_hit and number(threshold) else None,'valid_trial':valid_hit,'assessment_quality_status':q,'invalid_reason':None if valid_hit else 'anticipation' if number(rt) and rt<100 and is_new else t.get('status')})
            if setup:continue
            ctx=d.get('session_context',{}); end=d.get('session_end',{}); rest=[]
            # Original format repeats JSON in each work row. Read it once.
            for w in work_rows:
                if w.get('rest_intervals_json'):
                    rest=json.loads(w['rest_intervals_json']);break
            if d.get('active_rest'):rest=rest+[{**d['active_rest'],'partial':True}]
            for w in work_rows:
                ep=w['interval_id']; rid=run_by_ep.get(ep); m=summaries.get(rid,{}); r=runs.get(rid,{}); relevant=[x for x in rest if x.get('episode_id')==ep]; actual=minute(w.get('duration_ms')) if w.get('interval_status')=='completed' else None; initial=w.get('initial_work_min',w.get('planned_work_min')); revised=w.get('planned_work_min'); br=minute(r.get('actual_duration_ms')); additional=minute(total(relevant,'duration_ms')) if relevant else (0 if rid and r.get('run_status')=='completed' else None); planned=sum(x['planned_min'] for x in relevant if number(x.get('planned_min'))); complete=w.get('interval_status')=='completed' and status=='completed'; delta=actual-revised if number(actual) and number(revised) else None
                parts=day_parts(w.get('start_at'),w.get('end_at'),tz) if actual is not None else []; # only closed work intervals
                if is_new:
                    for date,mins in parts:daily[date]+=mins;all_days.add(date)
                day=study_day(w.get('start_at'),tz)
                rec={'participant_id':pid,'study_day':day,'session_id':sid,'episode_id':f'{sid}:{ep}','baseline_id':bid if is_new else w.get('baseline_run_id'),'work_goal':ctx.get('work_goal'),'sleep_hours':ctx.get('sleep_hours'),'sleep_reported_this_session':ctx.get('sleep_reported_this_session'),'session_alertness_rating':ctx.get('alertness_rating'),'session_context_date':ctx.get('local_date'),'planned_session_min':ctx.get('planned_session_min'),'session_recorded_work_min':minute(total(work_rows,'duration_ms')),'session_work_deviation_min':minute(total(work_rows,'duration_ms'))-ctx['planned_session_min'] if number(ctx.get('planned_session_min')) and status=='completed' else None,'goal_completion':end.get('goal_completion'),'interruption_reported':end.get('interruption_reported'),'interruption_description':end.get('interruption_description'),'work_start':w.get('start_at'),'work_end':w.get('end_at'),'initial_work_min':initial,'revised_work_min':revised,'timer_change_count':w.get('timer_change_count',0),'actual_work_min':actual,'observed_partial_work_min':minute(w.get('observed_elapsed_ms')) if actual is None else None,'work_deviation_min':delta,'initial_work_deviation_min':actual-initial if number(actual) and number(initial) else None,'reminder_triggered':bool(w.get('reminder_sent_at') or any(x.get('sent_at') for x in w.get('reminders',[]))),'reminder_response':'Continue selected' if w.get('continue_work_at') or any(x.get('continue_work_at') for x in w.get('reminders',[])) else 'No explicit response' if w.get('reminder_sent_at') or any(x.get('sent_at') for x in w.get('reminders',[])) else None,'break_initiation':('Early' if delta<-1/60 else 'Delayed' if delta>1/60 else 'On time') if delta is not None and w.get('end_reason')=='fruit_break' else None,'assessment_id':rid,'speed_change_pct':-100*m['speed_decline'] if number(m.get('speed_decline')) else None,'slow_rate_change_pp':percent(m.get('slow_rate_increase')),'recommendation':m.get('recommendation'),'user_decision':m.get('decision') or None,'user_decision_at':m.get('decision_at'),'rest_setup_opened_at':next((x.get('at') for x in d.get('interaction_events',[]) if x.get('type')=='rest_setup_opened' and x.get('episode_id')==ep),None),'extra_rest_start_at':relevant[0].get('start_at') if relevant else None,'final_rest_action':relevant[-1].get('end_reason') if relevant else None,'fruit_break_min':br,'initial_extra_rest_min':relevant[0].get('planned_min') if relevant else None,'total_planned_extra_rest_min':planned if relevant else None,'actual_extra_rest_min':additional,'rest_extension_count':max(0,sum(number(x.get('planned_min')) for x in relevant)-1),'total_break_min':br+additional if number(br) and number(additional) else None,'episode_status':'Completed' if complete and rid and r.get('run_status')=='completed' else 'Interrupted' if status=='interrupted' else 'Incomplete','session_status':status,'build_version':build,'daily_work_split_json':parts,'rest_reminders_dispatched':sum(bool(x.get('reminder_sent_at')) for x in relevant),'rest_partial':any(x.get('partial') for x in relevant),'observed_partial_rest_min':minute(sum(x.get('observed_elapsed_ms',0) for x in relevant if x.get('partial'))) if any(x.get('partial') for x in relevant) else None}
                episodes.append(rec)
        rows=episodes[ep_start:]; newrows=[r for r in rows if r['build_version']==version]; report=json.loads(su['payload']) if su else {}; dates=sorted(daily); person={'participant_id':pid,'study_start_date':dates[0] if dates else None,'study_end_date':su['unlocked_at'][:10] if su else None,'study_end_at':su['unlocked_at'] if su else None,'last_work_date':dates[-1] if dates else None,'study_status':'Ended' if su else 'Ongoing','baseline_datetime':baseline['created_at'] if baseline else None,'baseline_id':bid,'familiarization_completed':bool(p['familiarized_at']),'sleep_hours':base_context.get('sleep_hours'),'wake_time':base_context.get('wake_time'),'alertness_rating':base_context.get('alertness_rating'),'baseline_valid_trials':base_summary.get('valid_trials'),'baseline_p90_ms':base_summary.get('personal_p90_ms'),'baseline_mean_rt_ms':base_summary.get('mean_rt_ms'),'baseline_mean_reciprocal_rt':base_summary.get('mean_reciprocal_rt'),'baseline_slow_rate_pct':base_summary.get('personal_slow_rate_pct'),'total_study_days':len(dates),'total_sessions':len(work_sessions),'completed_sessions':sum(x['status']=='completed' for x in work_sessions),'interrupted_sessions':sum(x['status']=='interrupted' for x in work_sessions),'unfinished_sessions':sum(x['status']=='in_progress' for x in work_sessions),'total_work_min':sum(daily.values()),'total_fruit_breaks':sum(r['assessment_id'] is not None for r in newrows),'total_fruit_break_min':total(newrows,'fruit_break_min'),'total_extra_rest_min':total(newrows,'actual_extra_rest_min'),'daily_work_min_json':dict(daily),**{f'day{i}_work_min':daily.get((first+timedelta(days=i-1)).isoformat(),0) if first else None for i in range(1,4)},'study_sus_status':su['status'] if su else 'locked',**{f'sus_{i}':report.get(f'sus_{i}') for i in range(1,11)},'sus_score':report.get('sus_score')}
        people.append(person)
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for name,rows,keys in [('01_participants',people,['participant_id']),('02_work_break',episodes,['participant_id','session_id','episode_id']),('03_performance',performance,['participant_id','assessment_id']),('04_rt_trials',trial_data,['participant_id','assessment_id','trial_number'])]:z.writestr(name+'.csv',csv_bytes(rows,keys))
        with zipfile.ZipFile(io.BytesIO(legacy(c))) as old:
            for n in old.namelist():z.writestr('raw_backup/'+n,old.read(n))
        z.writestr('raw_backup/personal_baselines.json',json.dumps([{'participant_id':r['pid'],'session_id':r['session_id'],'created_at':r['created_at'],'baseline':json.loads(r['payload'])} for r in c.execute('SELECT * FROM personal_baselines')],indent=2))
        z.writestr('raw_backup/README.txt','Raw snapshots include all gameplay events, rest segments and interaction events. Derived exports exclude practice trials, retain invalid/partial assessments, and do not duplicate pooled trials. See application README for limitations.')
    return out.getvalue()
