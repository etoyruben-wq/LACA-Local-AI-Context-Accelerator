"""Project-local focus and notes. All free text is reference data."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .workspace import ContextItem, WorkspaceError, _read_json, _safe_relative, hash_file, utc_now


class Focus:
    def __init__(self, workspace):
        self.ws = workspace
        self.db = workspace.state_dir / "focus.sqlite"

    def connect(self):
        db = sqlite3.connect(self.db, timeout=10)
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS focus(slot INTEGER PRIMARY KEY CHECK(slot=1), task TEXT, step TEXT);
        CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, body TEXT NOT NULL, task TEXT,
            step TEXT, topic TEXT, source TEXT, digest TEXT, origin TEXT NOT NULL, observed TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS bindings(skill TEXT, version TEXT, task TEXT, step TEXT,
            PRIMARY KEY(skill,version,task,step));
        """)
        db.executescript("""
        CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY,task TEXT,step TEXT,paths TEXT,seen REAL);
        CREATE TABLE IF NOT EXISTS note_tags(id TEXT PRIMARY KEY,build TEXT,board TEXT,check_kind TEXT,previous TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS recommendations(skill TEXT,version TEXT,task TEXT,step TEXT,
            PRIMARY KEY(skill,version,task,step));
        """)
        return db

    @staticmethod
    def scope(task, step):
        if step and not task:
            raise WorkspaceError("step_requires_task")
        if any(x is not None and not x.strip() for x in (task, step)):
            raise WorkspaceError("empty_scope")
        return task, step

    def select(self, task=None, step=None, *, session=None, paths=()):
        self.scope(task, step)
        with closing(self.connect()) as db, db:
            if session is None:
                # Legacy single-user focus, never inherited by named chats.
                db.execute("INSERT OR REPLACE INTO focus VALUES(1,?,?)", (task, step))
            else:
                if not session.strip(): raise WorkspaceError("empty_session")
                rels = sorted({_safe_relative(self.ws.root, p)[1] for p in paths})
                db.execute("INSERT OR REPLACE INTO chats VALUES(?,?,?,?,?)",
                           (session,task,step,json.dumps(rels),time.time()))
        return {"session":session,"task":task,"step":step}

    def who(self):
        with closing(self.connect()) as db:
            return {"sessions":[{"session":r["id"],"task":r["task"],"step":r["step"],
                "declared_paths":json.loads(r["paths"]), "last_seen_unix":r["seen"],
                "activity":"recent" if 0 <= time.time()-r["seen"] <= 300 else "unknown"}
                for r in db.execute("SELECT * FROM chats ORDER BY id")]}

    def note(self, key, body, *, task=None, step=None, source=None, topic=None, origin="unspecified",
             build=None, board=None, check_kind=None, supersedes=None):
        self.scope(task, step)
        if not all(x.strip() for x in (key, body, origin)):
            raise WorkspaceError("note_requires_id_text_origin")
        digest = None
        if source:
            path, source = _safe_relative(self.ws.root, source)
            if not path.is_file():
                raise WorkspaceError("note_source_missing")
            digest = hash_file(path)
        with closing(self.connect()) as db, db:
            if db.execute("SELECT 1 FROM notes WHERE id=?", (key,)).fetchone():
                raise WorkspaceError("immutable_note_id")
            if supersedes:
                prior=db.execute("SELECT n.*,t.build,t.board,t.check_kind FROM notes n LEFT JOIN note_tags t USING(id) WHERE n.id=?", (supersedes,)).fetchone()
                if not prior or tuple(prior[k] for k in ("task","step","topic","build","board","check_kind")) != (task,step,topic,build,board,check_kind):
                    raise WorkspaceError("superseded_note_scope_mismatch")
                if db.execute("SELECT 1 FROM note_tags WHERE previous=?", (supersedes,)).fetchone():
                    raise WorkspaceError("note_already_superseded")
            db.execute("INSERT INTO note_tags VALUES(?,?,?,?,?)",(key,build,board,check_kind,supersedes))
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?)",
                       (key, body, task, step, topic, source, digest, origin, utc_now()))
        return {"note": key, "source_sha256": digest}

    def profiles(self):
        return _read_json(self.ws.state_dir / "skills.json", {"profiles":[]})["profiles"]

    def profile(self, skill, version):
        for p in self.profiles():
            if (p['skill_id'], p['version']) == (skill, version):
                return p
        raise WorkspaceError("unknown_skill_version")

    def link(self, file):
        # Only the operator-selected, explicit reusable definition is imported.
        path = Path(file).resolve(strict=True)
        raw = path.read_bytes()
        d = json.loads(raw)
        if set(d) != {"skill_id","version","instructions"} or not all(
                isinstance(v,str) and v.strip() for v in d.values()):
            raise WorkspaceError("invalid_shared_definition")
        from .workspace import hash_bytes
        return self.ws.add_skill_profile(d["skill_id"], version=d["version"], scope="project",
            provenance=str(path), metadata={"shared_definition_sha256":hash_bytes(raw)})

    def show(self, skill, version, spec_id=None):
        p = self.profile(skill, version)
        actions = p["metadata"].get("required_actions", [])
        if not isinstance(actions,list) or not all(isinstance(x,str) and x.strip() for x in actions):
            raise WorkspaceError("invalid_required_actions")
        if actions:
            spec=next((s for s in self.ws.list_specs() if s["spec_id"]==spec_id and s["status"]=="ACCEPTED"),None)
            if not spec: raise WorkspaceError("accepted_spec_required")
            allowed,denied=set(),set()
            for req in spec["requirements"]:
                for field,bucket in (("allowed_actions",allowed),("denied_actions",denied)):
                    vals=req.get(field,[])
                    if not isinstance(vals,list) or not all(isinstance(v,str) for v in vals):
                        raise WorkspaceError("invalid_spec_action_list")
                    bucket.update(vals)
            if set(actions)-allowed or set(actions)&denied:
                raise WorkspaceError("skill_actions_outside_spec")
        digest = p["metadata"].get("shared_definition_sha256")
        if digest:
            from .workspace import hash_bytes
            raw = Path(p["provenance"]).read_bytes()
            if hash_bytes(raw) != digest:
                raise WorkspaceError("shared_definition_changed_register_new_version")
            return dict(p, instructions=json.loads(raw)["instructions"])
        return p

    def bind(self, skill, version, task, step=None, mode="only"):
        if mode not in ("only","recommend"): raise WorkspaceError("unknown_binding_mode")
        self.scope(task, step)
        if not task:
            raise WorkspaceError("binding_requires_task")
        p = self.profile(skill, version)
        if p['scope'] == 'task' and p['task_id'] != task:
            raise WorkspaceError("binding_outside_skill_scope")
        with closing(self.connect()) as db, db:
            table = "bindings" if mode=="only" else "recommendations"
            db.execute(f"INSERT OR IGNORE INTO {table} VALUES(?,?,?,?)",(skill,version,task,step or ''))
        return {"skill": skill, "version": version,"task":task,"step":step}

    def items(self, session=None):
        with closing(self.connect()) as db, db:
            if session is None:
                row=db.execute("SELECT task,step FROM focus").fetchone()
            else:
                db.execute("UPDATE chats SET seen=? WHERE id=?", (time.time(),session))
                row=db.execute("SELECT task,step FROM chats WHERE id=?", (session,)).fetchone()
            task, step = tuple(row) if row else (None,None)
            notes = list(db.execute("SELECT n.*,t.build,t.board,t.check_kind FROM notes n LEFT JOIN note_tags t USING(id) WHERE n.id NOT IN (SELECT previous FROM note_tags WHERE previous IS NOT NULL) AND (task IS NULL OR task=?) AND (step IS NULL OR step=?) ORDER BY id",(task,step)))
            recommendations = list(db.execute("SELECT * FROM recommendations"))
            bindings = list(db.execute("SELECT * FROM bindings"))
        result = []
        if task:
            result.append(ContextItem("focus","active",f"Active task: {task}; step: {step or 'unspecified'}",True))
        for n in notes:
            state = "UNVERIFIED"
            if n['source']:
                try:
                    path,_ = _safe_relative(self.ws.root,n['source'])
                    state = "SOURCE_UNCHANGED" if hash_file(path)==n['digest'] else "STALE"
                except (OSError, WorkspaceError):
                    state = "STALE"
            disputed = n['topic'] and any(all(m[k]==n[k] for k in ('topic','build','board','check_kind','task','step')) and m['body']!=n['body'] for m in notes)
            result.append(ContextItem("note",n['id'],
                f"Note {n['id']} [{state}{'; REVIEW_DIFFERING_NOTES' if disputed else ''}] "
                f"build={n['build'] or '-'} board={n['board'] or '-'} check={n['check_kind'] or '-'} "
                f"source={n['source'] or n['origin']}: {n['body']}",True))
        for p in self.profiles():
            if p['scope']=='task' and p['task_id']!=task:
                continue
            rules=[r for r in bindings if (r['skill'],r['version'])==(p['skill_id'],p['version'])]
            if rules and not any(r['task']==task and (not r['step'] or r['step']==step) for r in rules):
                continue
            recommended=any(r["skill"]==p["skill_id"] and r["version"]==p["version"] and r["task"]==task and (not r["step"] or r["step"]==step) for r in recommendations)
            key=f"{p['skill_id']}@{p['version']}"
            result.append(ContextItem("skill",key,f"Skill {key}; recommended={recommended}; source={p['provenance']}; use skill-show for instructions",bool(recommended or rules or p['scope']=='task')))
        return result
