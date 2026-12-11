"""Timed narration, visual references and content-bound editorial reviews."""
import hashlib
import json
import sqlite3
import subprocess
import math
from contextlib import closing
from pathlib import Path
from .workspace import WorkspaceError, _safe_relative, hash_file, utc_now


def require(ok, message):
    if not ok:
        raise WorkspaceError(message)


def index(rows, label):
    require(isinstance(rows,list) and rows, "missing_"+label)
    out={}
    for r in rows:
        require(isinstance(r,dict) and isinstance(r.get("id"),str) and r["id"].strip(), "invalid_"+label)
        require(r["id"] not in out,"duplicate_"+label+":"+r["id"])
        out[r["id"]]=r
    return out


def track(rows):
    intervals=[]
    for r in rows.values():
        a,b=r.get("start_ms"),r.get("end_ms")
        require(type(a) is int and type(b) is int and 0<=a<b,"invalid_interval:"+r["id"])
        intervals.append((a,b,r["id"]))
    return sorted(intervals)


def analyse(ws, manifest, only=None, probe=False):
    mpath,_=_safe_relative(ws.root,manifest)
    plan=json.loads(mpath.read_text(encoding="utf-8"))
    require(isinstance(plan,dict) and plan.get("schema")==1 and isinstance(plan.get("episode"),str) and plan["episode"].strip(),"invalid_story_schema_or_episode")
    beats=index(plan.get("beats"),"beats"); shots=index(plan.get("shots"),"shots")
    references=plan.get("references",{})
    require(isinstance(references,dict),"invalid_references")
    bt=track(beats); st=track(shots)
    require(only is None or only in shots,"unknown_shot")
    issues=[]; results=[]; cache={}; durations={}
    def duration(name,expected,errors):
        path,rel=_safe_relative(ws.root,name)
        if rel not in durations:
            try:
                probe_out=subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",str(path)],capture_output=True,text=True,timeout=15,check=True)
                seconds=float(probe_out.stdout)
                durations[rel]=round(seconds*1000) if math.isfinite(seconds) else None
            except (OSError, ValueError, subprocess.SubprocessError):
                durations[rel]=None
        ms=durations[rel]
        if ms is None:errors.append("duration_unknown:"+rel)
        elif abs(ms-expected)>100:errors.append(f"duration_mismatch:{rel}:{ms}ms_expected_{expected}ms")
    def asset(name,errors):
        require(isinstance(name,str) and name.strip(),"missing_asset_path")
        path,rel=_safe_relative(ws.root,name)
        if rel not in cache:
            cache[rel]=hash_file(path) if path.is_file() else None
        if cache[rel] is None: errors.append("missing_asset:"+rel)
        return [rel,cache[rel]]
    for label,t in (("beat",bt),("shot",st)):
        end=0
        for a,b,k in t:
            if a!=end: issues.append(f"{label}_{'gap' if a>end else 'overlap'}:{k}")
            end=max(end,b)
    if max(b for _,b,_ in bt)!=max(b for _,b,_ in st):issues.append("track_end_mismatch")
    dbpath=ws.state_dir/"story_reviews.sqlite"
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS reviews(episode TEXT,shot TEXT,digest TEXT,actor TEXT,result TEXT,reason TEXT,stamp TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS review_lookup ON reviews(episode,shot)")
        for a,b,k in st:
            if only and only!=k:continue
            s=shots[k];errors=[];beat=beats.get(s.get("beat"))
            require(beat is not None,"unknown_beat:"+k)
            require(isinstance(beat.get("text"),str) and beat["text"].strip() and isinstance(s.get("visual"),str) and s["visual"].strip(),"missing_narration_or_visual:"+k)
            if not beat["start_ms"]<=a<b<=beat["end_ms"]:errors.append("outside_linked_narration")
            refs=s.get("refs");require(isinstance(refs,list) and all(isinstance(x,str) for x in refs),"invalid_shot_refs:"+k)
            inputs=[asset(beat.get("audio"),errors),asset(s.get("clip"),errors)]
            if probe:
                duration(s["clip"],b-a,errors)
                duration(beat["audio"],beat["end_ms"]-beat["start_ms"],errors)
            cards={}
            for key in refs:
                card=references.get(key)
                require(isinstance(card,dict) and isinstance(card.get("description"),str) and card["description"].strip(),"unknown_or_empty_reference:"+key)
                cards[key]=card;inputs.append(asset(card.get("image"),errors))
            digest=hashlib.sha256(json.dumps([beat,s,cards,inputs],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            row=db.execute("SELECT digest,result,actor,reason FROM reviews WHERE episode=? AND shot=? ORDER BY rowid DESC LIMIT 1",(plan["episode"],k)).fetchone()
            status="BLOCKED" if errors else "UNREVIEWED" if not row else "STALE" if row[0]!=digest else row[1]
            item=dict(shot=k,beat=beat["id"],digest=digest,status=status,errors=errors)
            if only:item.update(narration=beat["text"],visual=s["visual"],start_ms=a,end_ms=b,reference_cards=cards,clip=s["clip"],audio=beat["audio"],last_review=row[1:] if row else None)
            results.append(item)
    return dict(episode=plan["episode"],timeline_issues=issues,shots=results)


def command(ws,args):
    r=analyse(ws,args.manifest,args.shot,getattr(args,"probe",False))
    if getattr(args,"offset",0)<0: raise WorkspaceError("negative_offset")
    if args.story_action=="review":
        item=r["shots"][0]
        require(args.digest==item["digest"],"shot_changed_since_inspection")
        require(args.actor.strip() and args.reason.strip(),"review_requires_actor_and_reason")
        if args.result=="APPROVED":require(not item["errors"] and not r["timeline_issues"],"fix_timeline_or_assets_before_approval")
        with closing(sqlite3.connect(ws.state_dir/"story_reviews.sqlite")) as db, db:
            db.execute("INSERT INTO reviews VALUES(?,?,?,?,?,?,?)",(r["episode"],args.shot,args.digest,args.actor,args.result,args.reason,utc_now()))
        return {"status":"RECORDED","shot":args.shot,"result":args.result}
    if args.shot:return r
    pending=[s for s in r["shots"] if s["status"]!="APPROVED"]
    return {"status":"READY" if not pending and not r["timeline_issues"] else "NEEDS_REVIEW",
            "episode":r["episode"],"total":len(r["shots"]),"pending_count":len(pending),"pending":pending[args.offset:args.offset+25],
            "timeline_issues":r["timeline_issues"],"next_offset":args.offset+25 if args.offset+25<len(pending) else None}


def parsers(sub):
    p=sub.add_parser("story",help="Inspect timed story plans and record editorial reviews")
    children=p.add_subparsers(dest="story_action",required=True)
    for name in ("check","shot","review"):
        c=children.add_parser(name);c.add_argument("manifest");c.add_argument("--probe",action="store_true",help="Verify trimmed asset durations with ffprobe, tolerance 100 ms")
        if name=="check":c.set_defaults(shot=None);c.add_argument("--offset",type=int,default=0)
        else:c.add_argument("shot")
        if name=="review":
            c.add_argument("--digest",required=True);c.add_argument("--actor",required=True);c.add_argument("--reason",required=True)
            c.add_argument("--result",choices=["APPROVED","REWORK"],required=True)
