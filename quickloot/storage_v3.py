"""Split state, migration without overwriting legacy history, and single-writer lease."""
import contextlib
import base64
import zlib
import copy
import json
import os
from pathlib import Path
import tempfile
import uuid
from datetime import timedelta
from .market import now, timestamp

PREFIX='quickloot:v3:'
SECTIONS=('core','market','prefs','health')


def defaults():
    return {'core':{'version':3,'seen':{},'sent_hashes':{},'legacy_hashes':{},'delivery':{},'initialized':False},
            'market':{'quotes':{},'latest':{}}, 'prefs':{'watch':{},'basket':{},'fees':{},'saved':{},'muted':[],'offset':None,'paused':False,'savings':[]},
            'health':{'sources':{},'last_scan':None,'totals':{}}}


class StoreError(RuntimeError): pass


def pack(value):
    raw=json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()
    if len(raw)>8_000_000: raise StoreError('State section exceeds safe size')
    if len(raw)<1024: return raw.decode()
    return 'z1:'+base64.b64encode(zlib.compress(raw,6)).decode()


def unpack(value):
    if not isinstance(value,str): raise StoreError('Invalid state payload')
    try:
        if value.startswith('z1:'):
            obj=zlib.decompressobj()
            raw=obj.decompress(base64.b64decode(value[3:],validate=True),8_000_001)
            if len(raw)>8_000_000 or not obj.eof or obj.unconsumed_tail or obj.unused_data: raise StoreError('Invalid compressed state')
            return json.loads(raw)
        return json.loads(value)
    except (ValueError,zlib.error) as e: raise StoreError('Malformed state payload') from None


class Store:
    def __init__(self, backend=None, path=None, redis=None, legacy_loader=None):
        self.backend=backend or os.getenv('QUICKLOOT_STATE_BACKEND','local')
        if self.backend not in ('local','redis'): raise StoreError('Invalid storage backend')
        self.path=Path(path or 'state/v3-local.json')
        if self.backend=='redis' and redis is None:
            from .state import _redis
            redis=_redis
        self.redis=redis
        self.legacy_loader=legacy_loader
        self.data=None
        self.original=None
        self.owner=None

    @contextlib.contextmanager
    def lease(self, readonly=False):
        if readonly:
            yield
            return
        owner=uuid.uuid4().hex
        if self.backend=='redis':
            if self.redis('SET',PREFIX+'lock',owner,'NX','EX',600)!='OK': raise StoreError('Another scanner holds the lease')
        else:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            lock=self.path.with_suffix('.lock')
            try:
                with lock.open('x') as f: f.write(owner)
            except FileExistsError: raise StoreError('Local scanner already running; inspect stale lock before removal') from None
        self.owner=owner
        try: yield
        finally:
            self.owner=None
            if self.backend=='redis':
                self.redis('EVAL',"if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end",1,PREFIX+'lock',owner)
            else: lock.unlink(missing_ok=True)

    def load(self):
        if self.backend=='redis':
            raw=self.redis('MGET',*[PREFIX+s for s in SECTIONS],PREFIX+'manifest')
            if not isinstance(raw,list) or len(raw)!=len(SECTIONS)+1: raise StoreError('Invalid Redis response')
            if all(v is None for v in raw): data=None
            elif any(v is None for v in raw) or raw[-1]!='v3': raise StoreError('Incomplete v3 state; recover rather than resetting')
            else: data={s:unpack(v) for s,v in zip(SECTIONS,raw[:-1])}
        else:
            data=json.loads(self.path.read_text()) if self.path.exists() else None
        if data is None:
            data=defaults()
            # Import existing v2 state; Redis missing history fails closed in old loader.
            if self.legacy_loader is None:
                from .state import load_state
                legacy=load_state()
            else: legacy=self.legacy_loader()
            data['core'].update({k:copy.deepcopy(legacy[k]) for k in ('seen','initialized')})
            data['core']['legacy_hashes']=copy.deepcopy(legacy['sent_hashes'])
            self.original=None
        else:
            if not isinstance(data,dict) or any(not isinstance(data.get(s),dict) for s in SECTIONS) or data['core'].get('version')!=3:
                raise StoreError('Invalid v3 state')
            for s, fields in defaults().items():
                if not set(fields)<=set(data[s]): raise StoreError('Missing state fields')
                for k,v in fields.items():
                    if isinstance(v,(dict,list,bool)) and type(data[s][k]) is not type(v): raise StoreError('Invalid state field')
            self.original=copy.deepcopy(data)
        self.data=data
        return data

    def save(self,*sections):
        if not self.owner: raise StoreError('Write requires scanner lease')
        if self.original is None: sections=SECTIONS
        elif not sections: sections=SECTIONS
        dirty=[s for s in sections if self.original is None or self.data[s]!=self.original[s]]
        if not dirty: return False
        if self.backend=='redis':
            args=[]
            for s in dirty: args.extend((PREFIX+s,pack(self.data[s])))
            # Compare lease ownership and write all changed sections atomically.
            script="if redis.call('get',KEYS[1])~=ARGV[1] then return 0 end; for i=2,#KEYS do redis.call('set',KEYS[i],ARGV[i]) end; return 1"
            keys=[PREFIX+'lock']+args[::2]
            vals=[self.owner]+args[1::2]
            if self.original is None: keys.append(PREFIX+'manifest'); vals.append('v3')
            if self.redis('EVAL',script,len(keys),*keys,*vals)!=1: raise StoreError('State commit not confirmed')
        else:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            fd,tmp=tempfile.mkstemp(dir=self.path.parent,prefix='.v3-')
            try:
                with os.fdopen(fd,'w') as f: json.dump(self.data,f,ensure_ascii=False)
                os.replace(tmp,self.path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
            dirty=list(SECTIONS)
        if self.original is None: self.original={}
        for s in dirty: self.original[s]=copy.deepcopy(self.data[s])
        return True


def prune_core(core):
    current=now()
    for name,days,limit in [('seen',14,10000),('sent_hashes',1,4000),('legacy_hashes',1,4000)]:
        m=core[name]
        for k,v in list(m.items()):
            d=timestamp(v)
            if not d or current-d>timedelta(days=days): m.pop(k,None)
        for k in sorted(m,key=m.get)[:-limit]: m.pop(k,None)
    for k,v in list(core['delivery'].items()):
        d=timestamp(v.get('at'))
        if not d or current-d>timedelta(days=1): core['delivery'].pop(k,None)
    for k in sorted(core['delivery'],key=lambda k:core['delivery'][k]['at'])[:-3000]: core['delivery'].pop(k,None)
