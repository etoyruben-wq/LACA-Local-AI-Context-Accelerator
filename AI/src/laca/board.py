"""Project board backed by CoordinationStore. Run with python -m laca.board."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from .coordination import CoordinationStore


class Board:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.store = CoordinationStore(self.root / 'AI_STATE/coordination.sqlite')

    def fingerprint(self, name):
        p = (self.root / name).resolve()
        if Path(name).is_absolute() or '..' in Path(name).parts or not p.is_relative_to(self.root) or p == self.root:
            raise ValueError('output must be inside project')
        if not p.is_file():
            return None
        h = hashlib.sha256()
        with p.open('rb') as f:
            for chunk in iter(lambda: f.read(1048576), b''):
                h.update(chunk)
        return h.hexdigest()

    def act(self, kind, task, actor, note, *, auditor=None, spec=None, outputs=()):
        token = os.getenv('LACA_AGENT_TOKEN')
        if not note.strip():
            raise ValueError('describe work, evidence or next action')
        if kind == 'assign' and not self.store._policy().get(actor, {}).get('board_conductor'):
            self.store._verify_admin(os.getenv('LACA_COORD_ADMIN_TOKEN'))
        self.store._authorized(actor, token)
        with self.store._session() as db:
            db.execute('BEGIN IMMEDIATE')
            t = db.execute('SELECT * FROM tasks WHERE task_id=?', (task,)).fetchone()
            if not t:
                raise ValueError('create coordination task first')
            c = db.execute('SELECT * FROM board_cards WHERE task_id=?', (task,)).fetchone()
            files = {}
            if kind == 'assign':
                if c or t['status'] != 'assigned' or auditor not in self.store._policy() or auditor == t['assignee'] or not spec or not outputs:
                    raise ValueError('need assigned task, independent auditor, spec revision and promised files')
                for name in outputs:
                    self.fingerprint(name)
                db.execute('INSERT INTO board_cards VALUES (?,?,?,?,?)', (task,actor,auditor,spec,json.dumps(outputs)))
                status = 'assigned'
            elif not c:
                raise ValueError('no card')
            elif kind == 'submit':
                if actor != t['assignee'] or t['status'] != 'in_progress' or t['lease_expires_at'] <= time.time():
                    raise PermissionError('active assignee required')
                files = {p:self.fingerprint(p) for p in json.loads(c['outputs'])}
                if None in files.values():
                    raise ValueError('missing promised file')
                status = 'review'
            elif kind in ('accept','return'):
                if actor != c['auditor'] or actor == t['assignee'] or t['status'] != 'review':
                    raise PermissionError('assigned independent reviewer required')
                files = {p:self.fingerprint(p) for p in json.loads(c['outputs'])}
                last = db.execute("SELECT files FROM board_events WHERE task_id=? AND kind='submit' ORDER BY seq DESC LIMIT 1",(task,)).fetchone()
                if kind == 'accept' and files != json.loads(last[0]):
                    raise ValueError('files changed since submission')
                status = 'done' if kind == 'accept' else 'assigned'
            else:
                raise ValueError('unknown action')
            now = time.time()
            db.execute('UPDATE tasks SET status=?,updated_at=?,lease_expires_at=NULL WHERE task_id=?',(status,now,task))
            db.execute('INSERT INTO board_events(task_id,at,actor,kind,detail,files) VALUES(?,?,?,?,?,?)',(task,now,actor,kind,note,json.dumps(files)))
        return status

    def view(self, history=False):
        with self.store._session() as db:
            sql = ('SELECT * FROM board_events ORDER BY seq' if history else
                   'SELECT c.*,t.title,t.assignee,t.status,t.lease_expires_at,e.detail AS latest_note FROM board_cards c JOIN tasks t USING(task_id) JOIN board_events e ON e.seq=(SELECT max(seq) FROM board_events WHERE task_id=c.task_id) ORDER BY c.task_id')
            return [dict(row) for row in db.execute(sql)]


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action',choices=['html','show','history','assign','submit','accept','return'])
    p.add_argument('--root', default='.')
    for k in ('task','actor','note','spec','auditor'):
        p.add_argument('--'+k)
    p.add_argument('--output',action='append',default=[])
    a=p.parse_args()
    b=Board(a.root)
    if a.action == 'html':
        from html import escape
        print('<!doctype html><meta charset="utf-8"><title>LACA · Дошка рою</title><style>body{font:16px system-ui;margin:2em;background:#f2f6fa}article{background:white;padding:1em;margin:.6em 0;border-left:4px solid teal}small{color:#485563}</style><h1>Дошка рою</h1>')
        for title, rows in [('Хто над чим працює',b.view()),('Здача та аудит',b.view(True))]:
            print('<h2>'+title+'</h2>')
            for row in rows:
                print('<article>'+' · '.join('<small>'+escape(k)+'</small> '+escape(str(v)) for k,v in row.items() if v is not None)+'</article>')
        return
    if a.action in ('show','history'):
        result=b.view(a.action=='history')
    else:
        if not all((a.task,a.actor,a.note)):
            p.error('--task --actor --note required')
        result=b.act(a.action,a.task,a.actor,a.note,auditor=a.auditor,spec=a.spec,outputs=a.output)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()
